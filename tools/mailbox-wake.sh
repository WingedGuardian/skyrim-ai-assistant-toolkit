#!/bin/bash
# Stop (registered with asyncRewake): wake this Claude Code session when another agent session's mail arrives while
# it is idle. See docs/agent-mailbox.md.
#
# The host runs this in the background each time a turn ends. It waits in the shared core
# (tools/modding_harness/mailbox.py wait) until this session has mail to be woken for, and then tells the host by
# exiting 2 with one line on stderr; the host starts a turn and shows the model that line. The core says "wake"
# with exit 10 and the line on stdout.
#
# ONE RULE: this script exits 2 only for exactly that answer, and 0 for everything else. Python exits 2 by itself
# when it cannot open the script or parse its arguments. Passing its code through would wake the session at every
# turn end, and none of the mailbox's limits could act, because they live in the script that never ran. For the same
# reason this file must stay LF: bash exits 2 on the syntax error a CRLF copy gives (tests/test_mailbox_wake.py).
#
# NOT a guard, and outside skyguard and .claude/hooks/ like tools/session-charter.sh: it decides nothing. A crash
# wakes nobody, and the mail still shows with the next prompt.
#
# Every turn end runs this, so the common cases cost one bash start and no Python (builtins only; a fork costs
# 10-70 ms on Git Bash): the mailbox was never used on this machine, or waking is switched off.
IFS= read -r -d '' INPUT

case "${MODDING_HARNESS_MAILBOX_WAKE:-}" in [Oo][Ff][Ff]|0|[Ff][Aa][Ll][Ss][Ee]|[Nn][Oo]|[Dd][Ii][Ss][Aa][Bb][Ll][Ee]|[Dd][Ii][Ss][Aa][Bb][Ll][Ee][Dd]) exit 0 ;; esac

# The mailbox folder, as mailbox.home() finds it (the same lines as tools/session-charter.sh).
MBX="${MODDING_HARNESS_MAILBOX_DIR:-}"
if [ -z "$MBX" ]; then
    case "$OSTYPE" in
        msys*|cygwin*) _LAD="${LOCALAPPDATA:-${USERPROFILE:+$USERPROFILE/AppData/Local}}"
                       [ -n "$_LAD" ] && MBX="${_LAD//\\//}/modding-agent-harness/mailbox" ;;
        *) _XDG="${XDG_DATA_HOME:-${HOME:+$HOME/.local/share}}"
           [ -n "$_XDG" ] && MBX="$_XDG/modding-agent-harness/mailbox" ;;
    esac
fi
[ -n "$MBX" ] || exit 0
[ -e "$MBX/wake/OFF" ] && exit 0                      # `python tools/agent-mailbox.py wake off`
shopt -s nullglob
_SESSIONS=("$MBX"/sessions/*.json)
shopt -u nullglob
[ ${#_SESSIONS[@]} -gt 0 ] || exit 0                  # no session has ever joined: nobody to wait for

_SELF="${BASH_SOURCE[0]//\\//}"
case "$_SELF" in */*) TOOLS_DIR="${_SELF%/*}" ;; *) TOOLS_DIR="." ;; esac
_CWD="$PWD"
ROOT=""
CDPATH= cd -- "$TOOLS_DIR/.." >/dev/null 2>&1 && ROOT="$PWD"
CDPATH= cd -- "$_CWD" >/dev/null 2>&1
[ -n "$ROOT" ] || exit 0

# The hooks' interpreter, read as data from skyrim-paths.env (never sourced), as tools/session-charter.sh reads it.
PY=""
for _PATHS in "$ROOT/.claude/skyrim-paths.env" "$ROOT/skyrim-paths.env"; do     # the 3.x location first, so the root file wins
    [ -r "$_PATHS" ] || continue
    while IFS= read -r line || [ -n "$line" ]; do
        line="${line%$'\r'}"
        case "$line" in SKYGUARD_PYTHON=*) PY="${line#SKYGUARD_PYTHON=}" ;; esac
    done < "$_PATHS"
done
case "$PY" in \'*\') PY="${PY:1:${#PY}-2}"; PY="${PY//\'\\\'\'/\'}" ;; esac
[ -n "$PY" ] || exit 0

# A native Windows Python needs the Windows spelling of the install (same conversion as the guard wrappers).
WS="$ROOT"
_MSYS=""
case "$OSTYPE" in msys*) _MSYS=1 ;; cygwin*) [ -e /usr/bin/msys-2.0.dll ] && _MSYS=1 ;; esac
case "$_MSYS:$ROOT" in
    1:/[a-zA-Z]/*) WS="${ROOT:1:1}"; WS="${WS^}:${ROOT:2}" ;;
    1:/[a-zA-Z])   WS="${ROOT:1:1}"; WS="${WS^}:/" ;;
    1:/*)          WS="$(CDPATH= cd -- "$ROOT" 2>/dev/null && pwd -W 2>/dev/null)" ;;
esac
[ -n "$WS" ] || exit 0

# Python is started directly by this shell: the waiter finds its session through its own parent processes.
LINE="$("$PY" -B "$WS/tools/modding_harness/mailbox.py" wait 2>/dev/null <<<"$INPUT")"
CODE=$?
if [ "$CODE" -eq 10 ]; then
    case "$LINE" in MAILBOX:*) printf '%s\n' "$LINE" >&2; exit 2 ;; esac
fi
exit 0
