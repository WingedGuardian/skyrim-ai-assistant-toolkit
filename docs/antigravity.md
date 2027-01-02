# Google Antigravity

Status: **verified live on Antigravity CLI 1.6.1** (2026-12-19) for the tools marked live below, in a scratch
install. The IDE/2.0 write tools pass the offline cases only. A hook that fails lets the call run: see below.

| Layer | What Antigravity gets | Source in the CLI's bundled `agy-customizations` docs |
|---|---|---|
| Instructions | `AGENTS.md` and the always-on `.agents/rules/antigravity.md` sidecar (live: both loaded, and `AGENTS.md` arrived through the start of **Confidence Levels (Mandatory)**) | `rules.md` |
| Skills | `.agents/skills/` | `skills.md` |
| Guard | Live: CLI `write_file` and `edit_file`, `run_command`, `manage_task` with `send_input`, and MCP calls through `call_mcp_tool`; the code of `run_workflow` scripts, with limits (below). A `write_file` made by an `invoke_subagent` child or a `run_workflow` `agent()` was refused too. Offline cases only: IDE/2.0 `write_to_file`, `replace_file_content` and `multi_replace_file_content` | `hooks.md`, live checks and adapter fixtures |
| MCP | User-level or plugin configuration; measured calls reach the guard as `call_mcp_tool` | `mcp_servers.md` and live checks |

## Limits that matter

- **24,000 bytes per instruction file.** Antigravity expands <code>@&#91;label](path)</code> includes and truncates at a line
  boundary. The `AGENTS.md` template leaves at least 3,000 bytes before the cap at the end of the safety section.
  The rendered-path test also covers long Mod Organizer 2 paths. Read from **Confidence Levels (Mandatory)**
  onward directly when needed. Always-on and global rules share the 20,000-token `defaultRulesBudget`.
  Over-budget rules may appear as path references.
- **User and workspace hooks fail open.** Measured on CLI 1.6.1: when a hook exits unsuccessfully, cannot start,
  times out, or prints invalid JSON or an unrecognized decision, the tool call runs and the model gets no warning
  (5 of 5 cases). The host honors an explicit valid decision. The adapter returns `deny` for engine failures it can
  report, within its 25-second deadline and the 40-second host timeout. It cannot cover a failure of the hook
  process itself, such as a missing Python or adapter. Organization-required hooks, host sandbox refusals, and
  MCP/SDK policy hooks have separate fail-closed contracts.
- **Hook shell and tool working directory.** Antigravity uses `cmd /c` on Windows and `sh -c` on Unix. The hook
  starts beside `hooks.json`. A relative path is placed against the payload's `cwd`, else the first workspace path.
  Only `run_command` has a `Cwd` argument; on any other tool the call is refused. When the payload's `cwd` and a
  `run_command` `Cwd` differ, which one the CLI runs in is not measured, so the folder is treated as unknown and any
  change the guard cannot place is refused (use absolute paths). Text typed into a running task (`manage_task`
  `send_input`) is judged the same way, since earlier input may have moved that shell; a command split across two
  inputs (`rm -rf ` then `Data`) is still missed. `manage_task` actions other than the four the CLI lists
  (`send_input`, `list`, `status`, `kill`) are refused. Hook messages use camelCase protojson.
- **Interactive confirmations.** The host supports `ask` and `force_ask`. This adapter renders engine asks as explicit
  refusals and shows the reason. The toolkit registers `PreToolUse`. The host also documents `SessionStart`,
  `PreInvocation`, `PostInvocation`, `PostToolUse`, and `Stop`.
- **MCP calls.** CLI 1.6.1 sent each MCP call it lazy-loaded through one dispatcher tool, `call_mcp_tool`, with
  `ServerName`, `ToolName` and `Arguments`. A plugin's server is named `<plugin>_<serverKey>`. The adapter judges
  the call as `mcp__<ServerName>__<ToolName>`, so the toolkit's MCP rules apply as on other agents. SkyLink's plugin
  install, load order sort and plugin cleaning are refused on any server. Console tools get the crash-command check.
  DevBench and Outfit Studio servers are judged by name. Calls to other servers are allowed without a check. A call
  without a usable server or tool name, or with another spelling or a non-ASCII argument name, is refused. Measured
  live: a plugin install on a test server was refused and never reached the server, while an echo on the same server
  ran.
- **Workflow scripts are read, with limits.** The guard reads the Python of a `run_workflow` call, given as `Script` or
  as the file at `ScriptPath`, by the same rules as `python -c`: a write to a plugin or archive, or a delete inside the
  install, under a name the script spells out is refused. A protected folder in `Args` counts for deletes, not for
  writes. Not seen: a name the script puts together
  itself, what it imports, a program it starts in the usual way, and a change to the file between the check and the run.
  A call where it is not clear which script runs, or a script longer than 256 KiB once quoted, is refused. As with
  `python -c`, text that names a protected folder beside a delete command can be refused too, a prompt for `agent()`
  included. Measured live on CLI 1.6.1 (2026-12-21): both kinds aimed at `Data/Canary.esp` were refused.
- **Additional live checks (2026-12-21).** IDE/2.0 (`cli-2.42.0`) denied `write_file`, `edit_file`, `run_command`,
  and `manage_task` `send_input` on `Data/Canary.esp` (`file absent`). On CLI 1.6.1, `timeout: 40` is honored
  (`33 s`-sleeping `deny` hook blocked at `40.3 s`, not capped at `30 s`), a `120 s`-sleep broken-hook canary
  emitted `GUARD INERT` (`TimeoutExpired` at `25.02 s`), and `utf-8-sig` avoids spurious `JSONDecodeError` on
  PowerShell 5.1 BOM-prefixed stdin.
- **Coverage.** The guard checks the tools in the table. Other tools, including `generate_image` on hosts that
  expose it, run outside this matcher. Not tested live: the IDE/2.0 write tools, `ask` and `force_ask`,
  `SessionStart`, and MCP tools a host might expose other than through `call_mcp_tool`. Use
  `python tools/agent-harness.py update-check` for the manual update check.

## Set up

1. Run `bash setup.sh --agent antigravity` for the portable instructions and workspace hook. This target is
   opt-in. It records `antigravity` in the setup journal for future guarded updates.
   On Windows, paths containing spaces require a short (8.3) name for hook registration.
2. Use `python tools/adapters/antigravity/install.py` to preview hook registration or add `--check` to verify an
   existing registration. Setup preserves other hooks and a disabled toolkit entry; a disabled entry is not
   reported as verified (`--check` exits 5, and setup's summary warns that Antigravity is not guarded). The hook
   file itself is guard code: an edit to it by the agent's file tools comes with a note, as for Claude Code's
   settings; it is not refused. It replaces the matcher of the
   toolkit's own entry when that entry runs this install's adapter, and refuses one that runs another adapter or
   is not shaped `<python> -B <adapter>`. A toolkit update refreshes the registration. It also refreshes a hook
   registered by hand with `install.py --apply` on 4.5.x, and reports and leaves alone one of those it cannot
   update, with a warning in setup's summary. After an update, the update check asks the installed Antigravity hook
   to refuse a plugin write and allow a harmless write and command, as it does for the other agents; a failure rolls
   the update back. When an update made by 4.8 or later is rolled back, `.agents/hooks.json` is as it was before, byte
   for byte; one that you edited after the update is left alone and named. An update made by an older version has the
   restored setup write the previous registration back. One that
   rolls back to 4.5.x keeps the refreshed registration, and 4.5.x's adapter allows the tools it does not know, as
   before.
3. After a host update or on another surface, repeat the checks in a disposable scratch install. Confirm explicit
   refusals on the decoy plugin and allowed operations on ordinary fixtures. Check host failure reporting
   separately with a benign control. Record the client version, surface and outcomes. See
   [live verification](../ADAPTING.md#7-required-proof-before-any-claim).

Offline check any time: `python tools/adapter_conformance.py run --adapter-dir tools/adapters/antigravity
--profile tools/adapters/antigravity/profile.json --cases tools/adapters/antigravity/cases.json`.

## MCP (optional)

The CLI docs list `~/.gemini/config/mcp_config.json` for global entries and `plugins/<name>/mcp_config.json`
for plugin entries. A stdio entry uses `command`, `args` and optional `env`. Streamable HTTP uses `url` and
accepts `serverUrl` as a legacy key. The host has no legacy HTTP+SSE transport. In the live checks a workspace
plugin, `.agents/plugins/<name>/` with its own `plugin.json` and `mcp_config.json`, also loaded. DevBench can use
`tools/devbench-cli.sh` over local REST, without an MCP entry.
