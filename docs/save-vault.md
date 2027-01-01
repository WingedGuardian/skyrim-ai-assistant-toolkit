# The save vault

Since 4.1 the toolkit keeps **every settled version of every save** (the `.ess` and its `.skse` co-save, as one
pair) and of every settings INI, whatever changed it: you, the game, an agent, a script, a typo. Nothing asks first
and no rule reads a command to decide whether it touches a save. If a save is broken or lost, an earlier version is
in the vault.

This replaced the 4.0 save gate. That gate read every command's text to count the saves it changed, backed one or two
up and refused more until you typed an approval. Measured over 1,602 sessions it refused 191 commands and none of them
changed a real save; meanwhile a save changed by a script it could not read had no backup at all. The vault does not
depend on reading anything.

## What it does

- A watcher (`python tools/save_vault.py watch`) looks at every save folder the game reads every 15 seconds. A pair
  that has not changed for 20 seconds is copied in, hash-checked, and recorded. The game's own `.tmp` files are never
  copied.
- It also keeps every version of the INIs in the settings folder (`Documents/My Games/<game>/`), the one other thing
  with no copy anywhere.
- **Nothing is ever deleted from the vault.** A version that is already kept is not stored twice (files are stored by
  their hash), so a save you never change costs nothing more.
- A pair that disappears is recorded as `vanished`, with the last version kept.
- While the game or SteamVR runs, the vault never holds a live save open (it takes a hard-linked snapshot, so the
  game's save is never blocked) and it does at most one capture per look.

**Where it lives:** `%LOCALAPPDATA%\modding-agent-harness\save-vault\skyrim` (saves) and `...\skyrim-config` (INIs)
on Windows; `$XDG_DATA_HOME/modding-agent-harness/save-vault/` elsewhere. `SAVE_VAULT_DIR` moves it (the guard protects the vault only there or at the default;
`--vault` on the command line is for a one-off look, not a new home). It is outside
the game folder on purpose: a repair, an uninstall or a `git clean` there cannot reach it. It stops capturing when the
drive would drop under 2 GB free (`SAVE_VAULT_RESERVE_GB` changes that) and says so.

## Is it running?

Each Claude Code or Codex session starts with one line, `save vault: running (...)` or `save vault: NOT RUNNING`, and
starts the watcher when it is not running. Every agent's guarded tool call does the same check (one small file read),
so OpenCode and other hosts with no session start get it too. To check yourself:

```bash
python tools/save_vault.py status
```

After a start, the watcher first keeps what is new in your save folders in Documents, in the folders you named, and in
every folder it watched last time. The search of the game folder for `.protect-saves` folders can take minutes, so it
runs beside that: a folder you marked since the last run is watched once the search is done. Until the first pass is
finished the line says `WAITING FOR FIRST SWEEP`. `STALLED` means that the watcher still runs but has not finished a pass
for two minutes.

Windows: `bash setup.sh --save-vault-task` (or answering yes at setup) adds a sign-in task, so the watcher also runs
while no agent session is open. It needs no administrator rights; `python tools/save_vault.py uninstall-task` removes
it. The task also retries every ten minutes, so a watcher that did not start at sign-in, or stopped later, is back
within ten minutes. While a watcher runs, a retry exits at once without searching for save folders. A task registered
before this retry existed gets it from `python tools/save_vault.py install-task`. There is one such task per Windows
user: registering it from a second game folder replaces the first one's and says what is no longer watched. Without `pythonw.exe` the task has no
retry, because `python.exe` would open a console window each time. Linux: run `python tools/save_vault.py watch` from a `systemd --user`
unit, with `Restart=always`.

The watcher writes one line to `status/watch.log` in the vault folder each time it starts, and one when it stops on an
error, with the error. It runs without a console window, so this file is the only place such an error is kept. A
`NOT RUNNING` line shows its newest record; a start with no stop record means the watcher was ended from outside
(Windows shut down, or the process was ended).

`SKYGUARD_SAVE_VAULT=off` stops the session line and the automatic start. `SKYGUARD_HOUSEKEEP_SWEEP=off` (no
background jobs at all) also stops the automatic start; the session line still says when the watcher is not
running.

## Finding and restoring a version

```bash
python tools/save_vault.py status Quicksave0           # every kept version of that save, newest last
python tools/save_vault.py status --vanished           # every pair that disappeared, with its last version
python tools/save_vault.py restore Quicksave0 --to C:/Temp/back            # dry run: says what it would write
python tools/save_vault.py restore Quicksave0 --at 2026-11-10T21:00 --to C:/Temp/back --apply
```

- `--at TIME` picks the last version at or before that time; `--id ID` picks one exactly (from `status`).
- Where it goes: `--to DIR` (a new folder, never over a file there), `--as NEWNAME` (beside the original under another
  name), or `--replace` (over the current pair, which is kept as a version first). With none of these it puts a
  vanished pair back where it was.
- **Nothing is written without `--apply`.** A restore is all-or-nothing: every file is hash-checked before any is
  written. A restore into a save folder is refused while the game (or SteamVR) runs; run it again once it is
  closed. `--replace` removes the set-aside current pair only when its bytes are the kept version's; otherwise
  it stays beside the save as `.vault-old-*` and the event log names it.
- `--config` acts on the INI vault: `python tools/save_vault.py --config restore SkyrimPrefs --to C:/Temp/ini`.

Backups the 4.0 save gate took stay where they were and stay restorable:
`tools/skyguard.sh snapshot list --kind save`, `python tools/agent-harness.py save-list` / `save-restore`.
`python tools/save_vault.py import-legacy` copies a 3.x store (`.claude/backups/save-backups`) into the vault; it
never changes the old copies.

## Limits (measured or by design)

- **A version that exists for less than about 35 seconds** (20 s settle + 15 s look) may never be captured: two
  quicksaves inside that window keep the second.
- It protects only while the watcher runs. The session line and the per-call check say when it does not.
- The local vault normally shares a disk with the saves. Use a separate physical disk or NAS for protection against
  loss of that disk. A different volume can still be another partition on the same device.
- Folders the game does not read are not watched unless they hold a `.protect-saves` file, or you name them with
  `--folder` or `SKYRIM_SAVE_DIRS`. Set `SKYRIM_SAVE_DIRS` in the environment or in
  `skyrim-paths.env`. Use absolute paths separated by semicolons on Windows or colons on Linux.
  Quote the whole list in the file, especially if a folder contains spaces. Confirm the folders with
  `python tools/save_vault.py status --folders`.

## Manual mirror and scratch recovery

Choose a mirror folder with an existing parent on the separate disk or NAS. Both the save vault and its sibling INI
vault are included. The `copy` command previews by default. Use `--apply` while Skyrim and SteamVR are idle to
verify and publish a snapshot. Existing blobs are hashed again. Previous snapshots and retained blobs stay in place.

```bash
python tools/save_vault_mirror.py copy --to D:/SkyrimVaultMirror
python tools/save_vault_mirror.py copy --to D:/SkyrimVaultMirror --apply
python tools/save_vault_mirror.py status --mirror D:/SkyrimVaultMirror
python tools/save_vault_mirror.py restore --mirror D:/SkyrimVaultMirror --id VERSION_ID --to C:/Temp/Recovered --apply
```

Use the version ID from `status`, and pass `--kind config` for an INI. The newest complete snapshot is selected by
default. Use `--snapshot SNAPSHOT_ID` to select an earlier one. The restore command supports a preview without
`--apply` and publishes verified files under `restored/` in the new scratch folder. It uses the mirror alone.
The result is JSON and reports a verified snapshot, a skipped run, or an incomplete operation. Repeat an interrupted
copy with the same destination to reuse already verified objects. A corrupt object is reported with its path and
left for review. Scheduling and restoring directly to live folders are outside this manual recovery workflow.

## What the guard still refuses about saves

Deleting or moving a **whole** `Saves` folder, the settings folder that holds it, or everything in `Saves` at once
(`rm -rf Saves/*`) is still refused (S-DEL-CONFIG, S-MOVE-ROOT). Writing into the vault or the old backup stores is
refused (S-SAVE-STORE). The optional OS save locks (`tools/skyguard.sh save-lock on`) are unchanged: a locked save
cannot be deleted or changed by any non-administrator process. Everything else about a save (reading, copying,
editing, ReSaver `--apply`, a DevBench save) runs without a rule.
