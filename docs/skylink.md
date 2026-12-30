# SkyLink AI (recommended)

SkyLink AI is an SKSE plugin plus a local MCP server that gives your agent about 90 live tools inside the
running game: quests (stages, aliases, variables), followers, inventory, the player's build, weather, nearby
NPCs, and its own "is it safe to act now" check. It complements DevBench: DevBench is the toolkit's test bench
(console with output, Papyrus calls, scenarios, frame timing); SkyLink is a ready-made help desk.

The toolkit recommends it but does not bundle or install it. Like DevBench it is a **mod**: install it with your own mod manager.

## Which build

| Game | Mod | Notes |
|---|---|---|
| Skyrim VR | **SkyLink AI VR**, Nexus mod 195413 (a separate port) | VR 1.2.3 checked in a running VR game (2026-11-15): connection, the safety check, player, quests, followers, weather and the character blueprint all answered, and a weather write landed and was put back |
| Skyrim SE / AE | **SkyLink AI**, Nexus mod 175682 | SE 1.5.97, AE 1.6.1130–1.6.1170 and 1.7.104 with the matching SKSE (its mod page); not VR |

The SE/AE build does not load on VR, and the two have their own update pages: an update to one is not an
update to the other. Both need the **.NET 10 Runtime** (system software: install it yourself) and the current
Address Library for your game.

Newer versions are expected to work; the table records what was tested, not a ceiling.

## Register it for your agent

Point the agent at the server executable inside your installed mod (with Mod Organizer, the file in the
mod's own folder, because the agent runs outside MO2's virtual Data folder).

- **Claude Code**, project `.mcp.json`:
  ```json
  { "mcpServers": { "skylink_vr": { "type": "stdio",
      "command": "<game>\\Data\\SKSE\\Plugins\\SkyLinkAI_Server\\SkyrimMCP.Write.exe", "args": [] } } }
  ```
  (SE/AE 1.2.1+: the launcher `dotnet <...>\SkyLinkAI_Launcher\SkyLinkLauncher.dll`, per the mod's page.)
- **Codex**, project `.codex/config.toml`:
  ```toml
  [mcp_servers.skylink_vr]
  command = '<game>/Data/SKSE/Plugins/SkyLinkAI_Server/SkyrimMCP.Write.exe'
  startup_timeout_sec = 30
  tool_timeout_sec = 120
  ```
- **OpenCode:** register the executable as a local stdio server under `skylink_vr` in OpenCode's MCP settings.
- **Antigravity:** the CLI documents global `~/.gemini/config/mcp_config.json` and plugin `plugins/<name>/mcp_config.json`.
  In the chosen configuration's `mcpServers`, a stdio entry uses `"skylink_vr": {"command": "<server executable>", "args": []}`.
  A workspace plugin, `.agents/plugins/<name>/` with `plugin.json` and `mcp_config.json`, also loads. Its server is
  then named `<plugin>_<server key>`. Live SkyLink connectivity on this host is not verified.

The name `skylink_vr` is used for the SE/AE build too: the deny names below are built from it, so keep it.

Restart the agent after registering, launch the game, load a save, then ask it to run `check_connection`.

## Recommended: turn off its save and load tools

Its writes are on by default, including `save_game`, `load_save` and `load_most_recent_save`. Saving and
loading are best left to you: a save started from outside the game at the wrong moment has hung games before.
The toolkit's save vault keeps every version of every save either way, so this is advice, not a guard.
`take_snapshot` is described both as an observation and as a request to save; until that is settled, turn it off
too. Tool names can change between SkyLink versions, and a deny entry with a wrong name silently denies nothing:
check the names your version lists before relying on the list.

- Claude Code, `.claude/settings.local.json` (your own file; `.claude/settings.json` is the toolkit's, which an update may change):
  add `"mcp__skylink_vr__save_game"`, `"mcp__skylink_vr__load_save"`, `"mcp__skylink_vr__load_most_recent_save"`
  and `"mcp__skylink_vr__take_snapshot"` to `permissions.deny`. A denied tool no longer appears in the agent's tool
  list, which is how to confirm each name took effect.
- Codex: in its `[mcp_servers.skylink_vr]` table,
  `disabled_tools = ["save_game", "load_save", "load_most_recent_save", "take_snapshot"]`
  (`codex mcp get skylink_vr` lists them).
- OpenCode: if your host provides per-tool settings, use them and confirm all four tools are absent from its tool list.
- Antigravity: the toolkit's guard sees MCP calls made through `call_mcp_tool` (every call measured so far), but like
  the other agents it does not judge save tools.
  Per-tool filtering in the host is not verified: check that the running client exposes only the operations you
  intend to use before authorizing a live session.

## Using it with the toolkit

- For the live half of a quest diagnosis (stage, running, objectives) the `quest-doctor` skill uses DevBench, and,
  when SkyLink is registered, its quest stage, alias and variable reads.
- `game_snapshot.py` takes its snapshots from DevBench; SkyLink's `get_character_blueprint` is a second source.
- Its reads refuse while any menu or message box is open ("Queries require unpaused gameplay in a save-eligible
  state"): after a load, answer the mod prompts first (`bash tools/devbench-cli.sh safe` names what blocks).
- Read before you write, check the result after, and never blindly repeat a write that timed out: the mod's
  own guide warns that a queued write can still run later.
