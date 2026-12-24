# Skyrim toolkit roadmap

## Upcoming releases

| Release | Scope | Completion checks |
| --- | --- | --- |
| 4.7 | CI and repository maintenance · #40, #44, #47 | Measure the cold and repeat pre-push gate and verify that changed inputs or failed runs invalidate reuse. Check Skyrim and X4 against the same shared CI policy and retain their required jobs. Review remote branch tips against the landed 4.6 commit and preserve unique work before proposing deletions. |
| 4.7 | Antigravity CLI integration · #79–84 | Verify CLI and IDE tool mapping, explicit setup, guarded update rollback, and instruction truncation with configured paths. Use disposable workspaces to check client hook decisions and MCP interception. |
| 4.7 | Messages between agent sessions (Claude Code and Codex built on `session/4.7-integration`; OpenCode and Antigravity next) | Let Claude Code, Codex, OpenCode and Antigravity sessions on one machine post to a named session and read their own inbox through one MCP server, with no host-specific code. Treat a message as information, never as the user's approval. Verify delivery, ordering and an unreachable recipient in each host, and keep messages on the machine. |
| 4.7 | Recycle Bin and test-session restore | Delete an item permanently, instead of recycling it, only when a verified full copy exists at that moment, in Housekeep and its shared core and X4 copies. Hold a headless run's late SkyrimNet history write, keeping both copies, when the writer is uncertain, and refuse a request to keep a test session's history. Read the VR runtime load order from the save's co-save plugin list. |
| 4.8 | Save Vault startup and recovery · #69, #55, conditional #73 | Distinguish the first sweep from a stalled or stopped watcher. Restore synthetic saves and INIs from an opt-in off-drive mirror with the source unavailable. Exercise corruption detection and an interrupted mirror update while preserving the prior usable version. Adopt the shared snapshot change only after it lands and passes the large-pair, old-journal and interruption cases. Move #73 to 5.0 if it misses that window. |
| 4.9 | Modding tools and preservation · #57, #70, #49, #76, #56 | Flag confirmed LE animations in game-readable paths and warn on unknown formats. Document versioned fitting tools. Verify headless Blender exports with independent NIF readback. Exercise opt-in Outfit Studio fitting in a scratch workspace and after-exit backups on one designated profile. Keep mod activation with the manager. |
| 5.0 | Guards, agent hosts, launcher and updater · #34–37, #41, #46, #48, #50, #33, #45, #53, #63, #71, #72 | Fix real-path replay before measuring guard costs. Verify reviewed hook and host behavior, including live Claude Code validation in a Claude Code session. Qualify launcher and recovery changes. Verify release attestation before enabling optional sync. Carry #73 here if its shared dependency misses 4.8. |

## 4.3.2 closeout

The [4.3.2 GitHub release](https://github.com/WingedGuardian/skyrim-ai-assistant-toolkit/releases/tag/v4.3.2) published from `5b2f86b`. The local Nexus pack passed the GitHub digest and source-commit checks. [#32](https://github.com/WingedGuardian/skyrim-ai-assistant-toolkit/issues/32) closed against the shipped test correction. The daily update check and opt-out shipped in 4.3.0. The previously named 4.4 branch shipped in 4.3.1. The review found no 4.3.3 milestone.

## 4.4 release work

| Work | Acceptance |
| --- | --- |
| ZIP provenance | GitHub attests the verified installer ZIP to the release workflow, tag and source commit. The updater reports what it verified and refuses a failed attestation when required. |
| Pre-push work | Not in 4.4.0; carried to the next release. Keep the small gate for branch pushes. Reuse complete GitHub qualification for a single new release tag on its exact public commit. Measure RAM in Skyrim, the shared core, and X4. Preserve machine reserve and X4 identifier scans. |
| Housekeep | Preflight archive restore outputs, probe reads on the actual local volume, reconcile share and retirement-marker behavior, and carry an overall deadline and explicit outcome through recycling. Check the older deadline branch against current code. Verify shared helper hashes with X4 at pinned refs. |
| Guard and package | Use the same path rules for explicit moves and readable PowerShell splats. Keep the protected-root refusal when an unreadable splat leaves the source uncertain. Exercise clean and upgraded packages, local settings, rendered agent hosts, ledger checks, Windows reparse points where applicable, and visibility of required skips. |
| Skyrim VR recovery | Rehearse offline, then verify the existing run and restoration workflow in one separately approved Skyrim VR run. Record readiness, logs, crash and process outcomes, and save, configuration and SkyrimNet database verification. |

Skyrim 4.4 uses its existing recovery path. A shared snapshot API stays on the [core roadmap](https://github.com/WingedGuardian/modding-agent-harness) and the runtime migration follows its qualification.

## Follow-on backlog

| Owner | Work to carry forward |
| --- | --- |
| Skyrim tooling | Manager-aware Git deployment and packaging design for 4.5. Preview a selected commit, verify the package and destination, preserve edits, and prove rollback. Keep mod-manager and load-order authority. |
| Skyrim runtime | Review `feat/launch-queue` and `feat/shared-claims` against the approved existing lifecycle. Reconcile native observation and context branches and the DevBench, SkyLink, quest-doctor and live inspection work before expanding the supported companion setup. |
| Skyrim install and agent support | Reconcile companion discovery, setup, repair, and Codex, OpenCode and Antigravity work against the shipping adapters. Preserve the unmerged capability and qualification evidence with each decision. |
| Skyrim maintenance | Compare historical guard corpus, private-runtime qualification, Housekeep, release-review and mod-update branches to the shipped equivalent by behavior. Keep unique evidence and give each still-needed change a work item. Retain the install Housekeep dry run as an operator-directed check. |
| Shared core | Track launcher and candidate-filter compatibility, recycler deadlines and filesystem measurements, typed grant policy, and shared snapshot recovery in the owning repo. |
| Upstream and X4 | Track SkyrimNet in its upstream issue. Use the X4 roadmap for its engine tools, game-specific ledger findings, Nexus schedule, and later UI Lua work. Carry shared Housekeep and validation findings back to Skyrim when reproduced. [X4 4.4 milestone](https://github.com/WingedGuardian/x4-ai-toolkit/milestone/2) |

Record an owner, milestone and evidence for every issue, PR and branch carryover. Close shipped work by commit or release link and record the reason for any deferred or superseded item.
