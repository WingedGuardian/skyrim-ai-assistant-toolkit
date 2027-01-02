# Skyrim toolkit roadmap

## Upcoming releases

| Release | Scope | Completion checks |
| --- | --- | --- |
| 4.7 | CI and repository maintenance · #40, #44 (built) | The pre-push gate reuses a pass only for unchanged inputs. Skyrim and X4 use the same shared CI policy and keep their required jobs. |
| 4.7 | Antigravity · #79–84 (built), #91 with pull request #93 | CLI and IDE tools, MCP calls and the code of workflow scripts reach the guard. Setup installs and updates the hook. The docs name what is not seen. |
| 4.7 | Messages between agent sessions (built for Claude Code, Codex, Antigravity and OpenCode), with OpenCode's setup guide · #88 | One machine-local mailbox. A message is a teammate's request and never the user's approval. Delivery, order and an unreachable recipient are verified in each host. |
| 4.7 | Test runs keep their queue turn · #95 (built) | A runner that holds the turn restores its files before the slots are free. One real game run confirms it. |
| 4.7 | Mod Organizer 2's Root Builder (built) | Setup and `skydoctor` warn before it moves the toolkit out of the game folder, and name the exclusions to add. |
| 4.7 | Reports from users · #85, #92 | The hook canary grades only this install's sessions, and only calls made since their log began. The docs say which common modding MCP servers the guard does not judge and why, each server's names checked against its own tool list. |
| 4.7 | Every session starts its own task list · #96, with core #61 | A new session is asked for its mission at the first prompt, on every supported agent. |
| 4.7 | One launch queue per PC | Without any setup, Skyrim and X4 sessions on one PC wait for each other before they start a game. The code lives in the shared core; an existing machine setting still wins. |
| 4.7 | Test-session restore · #73 (built) | A headless run leaves nothing in SkyrimNet: its databases, `SkyrimNet.yaml` and the state files of IntelEngine, RumourEngine and STFU go back. A late write is held, with both copies, when the writer is uncertain. Files over 64 MiB can be listed. |
| 4.8 | Housekeep keeps disk use steady | Asks before it does anything, works without a second drive, has a size limit that somebody hears about, and clears compiler leftovers of old builds. An item is deleted for good, instead of recycled, only when a verified full copy exists at that moment. Shared parts then move to the core. |
| 4.8 | Skyrim VR load order from the save | The order of Dawnguard, HearthFires and Dragonborn is read from the save's co-save, so skyrim-winner answers and House Carl writes on VR without `SKYRIM_RUNTIME_ORDER` set by hand. |
| 4.8 | Save Vault startup and recovery · #69, #55 | The first sweep, a stalled watcher and a stopped one read differently. Synthetic saves and INIs are restored from an opt-in off-drive mirror with the source unavailable, also after an interrupted mirror update. |
| 4.8 | Save vault on a second drive | An opt-in copy of the vault goes to another drive: it only adds, checks every copy and never runs while the game does. |
| 4.8 | Updates and helpers · #89, #94, #47 | A rolled-back update restores local hook registrations byte for byte. Child processes of unattended tools get no inherited input, a time limit and no window. Merged remote branches are removed after their unique work is checked. |
| 4.8 | A list of game files that go back after every test · #63 (built) | Mods that rewrite their settings when a save loads no longer leave the user's changed: the files the user lists are put back after every queued run. |
| 4.8 | House Carl and mesh notes · #86, #70 | A forward into an active plugin on Windows is written and checked. The mesh skill covers BodySlide 5.6.3's commands, armature selection on export, and body slots. |
| 4.9 | Modding tools and preservation · #57, #49, #76, #56 | Flag confirmed LE animations in game-readable paths and warn on unknown formats. Verify headless Blender exports with independent NIF readback. Exercise opt-in Outfit Studio fitting in a scratch workspace and after-exit backups on one designated profile. Keep mod activation with the manager. |
| 4.9 | More tools for modders | Frame-rate comparisons over several headless runs. A check that a patch still matches the records it copied. The contents of a Nexus file without downloading it. Music files renamed so that the game plays them. Each works on SE, AE and VR, or says where it does not. |
| 5.0 | Guard · #34–37, #41, #46, #48, #50 | Fix real-path replay before measuring guard costs. `skydoctor` runs the must-refuse and must-allow controls. Verify reviewed hook and host behavior, including live validation in a Claude Code session. |
| 5.0 | Launcher, builds and updater · #33 (resources and per-game slots remain), #45, #53, #71, #72 | Admit a launch by free resources. Agree on one native build at a time across worktrees. Verify release attestation before enabling optional sync. |

"Built" means done on the release branch; the issue closes when that release is merged.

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
