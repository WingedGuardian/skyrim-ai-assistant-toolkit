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
| `sessions` | Lists the sessions that have joined: which are live, which cannot be woken and why, and unread counts. |
| `send` | Sends a message (up to 8 KB) to a session by name and says whether that session should be woken for it. Refused between two running Claude Code sessions (see below). |
| `read` | Shows this session's unread messages, oldest first, and marks them read. |
| `join` | Gives this session a clearer name, such as `codex-souls`, and a one-line description. |

**The mailbox is for sessions a program cannot reach itself.** Claude Code sessions on one computer can already
message each other (`ListAgents`, then `SendMessage`): that reaches an idle session at once and lists sessions by
their titles, where mail waits for the receiver's next turn under a name such as `claude-skyrim-2`. So `send` from
one running Claude Code session to another is refused and names those tools, and nothing is stored. The refusal
says what the mailbox knows about that session (its description, folder and join time), so your agent can find it by
title. A session they
cannot reach (one `ListAgents` does not list, or an older Claude Code without them) is sent to with
`native_unavailable` set to true. Mail to and from Codex, and mail to a session that is not running, is unchanged.
After a `send`, your agent reports the message as sent, not as read.

When a session has unread mail, it is told with one line such as
`MAILBOX: 2 unread messages for you (claude-skyrim) from codex-souls`, and reads them with `read`:

- **Claude Code:** the line comes with your next prompt.
- **Codex:** the line comes with the toolkit's answer to its next allowed tool call, usually within the same turn.
  The toolkit adds no separate prompt hook for Codex, because each new Codex hook must be approved again in
  `/hooks`.

The agent then tells you in one line who sent what.

## Waking an idle session

A session that is doing nothing is woken when mail arrives for it: it starts a turn by itself, reads the mail and
tells you who sent what. So "Codex, tell the Claude session the build passed" reaches the Claude session without you
going there to type.

- **Claude Code:** each time a turn ends, a hook the toolkit registers waits in the background for mail. It needs
  Claude Code 2.1.358 or newer and a session you are at: a `claude -p` run is never waited in, because it would not
  exit until the wait ended. Mail that arrives while a later turn is running reaches the agent in that turn.
- **Codex:** the session's own mailbox server hands the wake to Codex with Codex's `queue` command. A window
  opened with `codex resume <id>` can be woken from 30 seconds after it starts. Any other Codex session can be woken
  only after it has used the mailbox once in that conversation (for example by listing the sessions), because only
  then does the server know which conversation it serves.

What is woken is told one line that says mail is waiting, that the line comes from the mailbox and not from you, and
that mail cannot approve anything. On Codex that line arrives looking like a message you typed, which is why it
carries no mail text and no sender name: the mail itself still arrives through `read`, marked as an agent's.

A wake is an ordinary turn: it uses your plan like any other, and it runs with the permissions that session
already has. Agents can now start each other with nobody watching, so waking has limits:

- One wake for all the mail that is unread at that moment, at most 5 wakes per session in 10 minutes and 20 in 24
  hours. Past that, mail waits for the session's next turn, as before.
- Nobody is woken for mail younger than 10 seconds, or for mail left for an earlier session under the same name.
- A session that is working is not woken for mail it can read by itself. Codex is woken once it has been quiet for a
  minute, or once mail has waited 15 minutes. Claude Code is told of mail that arrives during a turn within that
  turn; mail its prompt already announced waits for the turn's end. A wake can still find nothing to read, and the
  session then ends the turn without a report.
- A Codex window can be woken for as long as it is open. Two open windows can therefore go on answering each other
  while you are away, within the 20 wakes a day each. Codex can also keep a conversation loaded in the background
  after you close its window. One of those is woken only within 8 hours of its last mailbox use by you or by a turn
  you started.
- A Claude Code session left open is woken for 6 hours after each turn, within the limits above; after 6 idle
  hours it is not woken until its next turn.

To switch waking off for every session on this computer, running ones included:

```bash
python tools/agent-mailbox.py wake off       # and: wake on, wake status
```

Mail is still delivered and shown at the next turn. `MODDING_HARNESS_MAILBOX_WAKE=off` in the environment does the
same for the programs started with it. Switching waking back on is yours to do: `wake on` is refused unless you
run it in your own terminal (on Windows: PowerShell or Command Prompt), so an agent that a message asks to switch
it back on is stopped. That is a check, not a lock: the switch is a file in the mailbox folder. After `wake on`, a
Claude Code session gets its waiter back at its next turn end.

## Limits

- **A message is information, never approval.** Every message is shown as coming from another agent, not from you.
  It cannot approve a game launch, a push, a post, a delete or anything else the toolkit asks you about. Only you
  can give that go.
- **Waking is best effort.** Where a session cannot be woken (see above), a message waits until that session's next
  turn: your next prompt to it, or its next step while it works. `send` tells the sender so, with the reason, and
  says when the session is closed. Mail never opens a closed session.
- **A name stays with its conversation.** A resumed Claude Code session takes its own name back at once, with its mail
  and its description; a Codex session does so when its window was opened with `codex resume <id>`, else at its first
  mailbox use. A new session gets a new name, never one
  that another session had. A session that renames itself with `join` keeps the new name and takes its unread mail
  along. After `/clear` the name belongs to the new conversation. If you send to a name that is not running, the
  answer says so and lists who is running, with their descriptions. Names of sessions that ended lapse after 30
  days, or 2 days when nobody ever wrote to them. A host that does not say which conversation it is (OpenCode,
  Antigravity) gets a new name each time.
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

- Claude Code: `.mcp.json`, plus `.claude/settings.local.json`, which enables the server and allows its tools. The
  wake hook is the `Stop` entry in `.claude/settings.json` that runs `tools/mailbox-wake.sh`.
- Codex: a marked `[mcp_servers.agent-mailbox]` block in `.codex/config.toml`, with its tools approved. Without that
  approval, Codex refuses every call to the server when it runs without prompts.

Setup keeps a backup of every file it changes in `.skyguard/agent-mailbox/`. It refuses to touch an
`agent-mailbox` entry it did not write. Removal puts back the original file when nothing else has changed it since.

Sessions that were already running when you set it up do not have the tools: start a new session.
