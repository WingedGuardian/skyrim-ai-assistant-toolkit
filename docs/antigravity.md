# Google Antigravity

Status: **offline conformance verified.** Live Antigravity interception and refusals still need scratch canaries.
Until then, get user approval before changing game files.

| Layer | What Antigravity gets | Source in the CLI's bundled `agy-customizations` docs |
|---|---|---|
| Instructions | `AGENTS.md`; discovery of the optional `.agents/rules/antigravity.md` sidecar still needs a CLI canary | `rules.md` |
| Skills | `.agents/skills/` | `skills.md` |
| Guard | CLI `write_file` and `edit_file`; IDE/2.0 `write_to_file`, `replace_file_content` and `multi_replace_file_content`; `run_command` and `manage_task` with `send_input` | `hooks.md` and offline adapter fixtures |
| MCP | User-level or plugin configuration | `mcp_servers.md` |

## Limits that matter

- **24,000 bytes per instruction file.** Antigravity expands <code>@&#91;label](path)</code> includes and truncates at a line
  boundary. The `AGENTS.md` template leaves at least 3,000 bytes before the cap at the end of the safety section.
  The rendered-path test also covers long Mod Organizer 2 paths. Read from **Confidence Levels (Mandatory)**
  onward directly when needed. Always-on and global rules share the 20,000-token `defaultRulesBudget`.
  Over-budget rules may appear as path references.
- **User and workspace hooks fail open** when the command cannot start, exits unsuccessfully, times out, or
  produces invalid JSON or an unrecognized decision. The host honors an explicit valid decision. The adapter
  returns `deny` for engine failures it can report, within its 25-second deadline and the 40-second host timeout.
  Organization-required hooks, host sandbox refusals, and MCP/SDK policy hooks have separate fail-closed contracts.
- **Hook shell and tool working directory.** Antigravity uses `cmd /c` on Windows and `sh -c` on Unix. The hook
  starts beside `hooks.json`. For a relative tool path, the adapter uses `args.Cwd`, then the payload's `cwd`,
  then the first workspace path. Hook messages use camelCase protojson.
- **Interactive confirmations.** The host supports `ask` and `force_ask`. This adapter renders engine asks as explicit
  refusals and shows the reason. The toolkit registers `PreToolUse`. The host also documents `SessionStart`,
  `PreInvocation`, `PostInvocation`, `PostToolUse`, and `Stop`.
- **Coverage.** The guard checks the tools in the table. Other tools, including `generate_image` on hosts that
  expose it, run outside this matcher. MCP calls, delegation, workflows, and tool calls made by subagents still
  need live verification. Use `python tools/agent-harness.py update-check` for the manual update check.

## Set up

1. Run `bash setup.sh --agent antigravity` for the portable instructions and workspace hook. This target is
   opt-in. It records `antigravity` in the setup journal for future guarded updates.
   On Windows, paths containing spaces require a short (8.3) name for hook registration.
2. Use `python tools/adapters/antigravity/install.py` to preview hook registration or add `--check` to verify
   an existing registration. Setup preserves other hooks and a disabled toolkit entry. When a guarded update
   reports hook drift, repair it with explicit Antigravity setup before retrying the update.
3. Qualify the host in a disposable scratch install. Confirm explicit refusals on the decoy plugin and allowed
   operations on ordinary fixtures. Check host failure reporting separately with a benign control. Record the
   client version, surface and outcomes. See [live verification](../ADAPTING.md#7-required-proof-before-any-claim).

Offline check any time: `python tools/adapter_conformance.py run --adapter-dir tools/adapters/antigravity
--profile tools/adapters/antigravity/profile.json --cases tools/adapters/antigravity/cases.json`.

## MCP (optional)

The CLI docs list `~/.gemini/config/mcp_config.json` for global entries and `plugins/<name>/mcp_config.json`
for plugin entries. A stdio entry uses `command`, `args` and optional `env`. Streamable HTTP uses `url` and
accepts `serverUrl` as a legacy key. The host has no legacy HTTP+SSE transport. Workspace MCP configuration and
PreToolUse interception of MCP calls still need live verification. DevBench can use `tools/devbench-cli.sh`
over local REST, without an MCP entry.
