---
trigger: always_on
---

# Skyrim toolkit: notes for Google Antigravity

- Antigravity limits each instruction file to 24,000 bytes after include expansion and applies a separate aggregate
  rules budget. `AGENTS.md` puts the safety rules, saves and file locks first. Read from
  **Confidence Levels (Mandatory)** onward with your file tool at the start of a session.
- `AGENTS.md` says "Codex" in places; where a rule names a host, read it as applying to you unless it is about Codex
  configuration files.
- The toolkit's guard runs as your PreToolUse hook only if `.agents/hooks.json` registers it
  (`bash setup.sh --agent antigravity`). On CLI 1.6.1 it judged file writes and edits, shell commands, task input
  and MCP calls, and refused protected writes made by subagents and workflow agents. If the hook itself fails, the
  host runs the call and does not tell you. A refusal that says GUARD INERT means nothing was checked: tell the user.
- `run_workflow` (`Script` and on-disk `ScriptPath`) is translated to bash-quoted `python -c` for the guard's AST checks;
  still prefer file tools for writes because runtime-computed Python filenames are not resolved by literal AST checks.
- No hook tells you when a newer toolkit release is out. At the start of a session run
  `python tools/agent-harness.py update-check` (it asks GitHub at most once a day); if it prints `"update_available": true`,
  tell the user once in that session and offer the update (skill `toolkit-update`, in `.agents/skills/`).
- Details: `docs/antigravity.md`.
