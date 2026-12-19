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
  (`python tools/adapters/antigravity/install.py --apply`). The adapter passes offline conformance. The host can
  allow a call when a user or workspace hook fails. Until live interception and refusal are verified in a scratch
  install, ask the user before changing any game files.
- No hook tells you when a newer toolkit release is out. At the start of a session run
  `python tools/agent-harness.py update-check` (it asks GitHub at most once a day); if it prints `"update_available": true`,
  tell the user once in that session and offer the update (skill `toolkit-update`, in `.agents/skills/`).
- Details: `docs/antigravity.md`.
