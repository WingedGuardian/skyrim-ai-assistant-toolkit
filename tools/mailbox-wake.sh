#!/bin/bash
# Stop (registered with asyncRewake): wake this Claude Code session when another agent session's mail arrives while
# it is idle. See docs/agent-mailbox.md.
#
# The host runs this in the background each time a turn ends. It waits in the shared core
# (tools/modding_harness/mailbox.py wait) until this session has mail to be woken for. The core says "wake" with
# exit 10 and one line on stdout; this script then puts that line on stderr and exits 10 too. The registered command
# (.claude/settings.json) turns exactly exit 10 into the host's wake signal, exit 2, and every other code into 0.
#
# WHY TWO STEPS: the host wakes the session on exit 2, and exit 2 is also what Python gives when it cannot open the
# script and what bash gives when it cannot parse THIS file (a CRLF copy, a half-written one). A wake at every turn
# end would follow, and none of the mailbox's limits could act, because they live in code that never ran. So no
# code of this file's own making is 2, and the mapping lives in the command, outside the file that could be broken.
# The body is one function and the last line calls it and exits, so bash has read the whole file before it runs
# any of it: a waiter that lasts for hours never reads the rest of a file that was edited meanwhile.
#
# NOT a guard, and outside skyguard and .claude/hooks/ like tools/session-charter.sh: it decides nothing. A crash
# wakes nobody, and the mail still shows with the next prompt.
#
# Every turn end runs this, so the common cases cost one bash start and no Python (builtins only; a fork costs
# 10-70 ms on Git Bash): the session is not an attended one, the mailbox was never used here, or waking is off.
main() {
set +o errexit +o nounset +o xtrace +o noglob +o posix   # whatever the environment switched on (SHELLOPTS, BASH_ENV)

# Only a session someone is at. `claude -p` and SDK runs do not exit until this hook does (MEASURED, Claude Code
# 2.1.358: a 40 s hook held `claude -p` for 40 s), so a waiter would hold each of them for hours. The host marks
# them CLAUDE_CODE_SESSION_ATTENDED=0. A host that does not say is not waited in either.
[ "${CLAUDE_CODE_SESSION_ATTENDED:-}" = 1 ] || return 0

# Only a host on which this was measured to run in the background. One that does not know `asyncRewake` would run
# this as an ordinary Stop hook and hold every turn end until mail came. The host names its version in AI_AGENT
# (claude-code_2-1-358_agent); 2.1.358 is the version measured. A host that does not say is not waited in.
# Three plain numbers or no wait, and the comparison says "new enough" (a failed one also means no wait).
[[ "${AI_AGENT:-}" =~ ^claude-code_([0-9]{1,6})-([0-9]{1,6})-([0-9]{1,6})_ ]] || return 0
_MAJOR=$((10#${BASH_REMATCH[1]})); _MINOR=$((10#${BASH_REMATCH[2]})); _PATCH=$((10#${BASH_REMATCH[3]}))
(( _MAJOR > 2 || (_MAJOR == 2 && (_MINOR > 1 || (_MINOR == 1 && _PATCH >= 358))) )) || return 0

IFS= read -r -d '' INPUT

_SWITCH="${MODDING_HARNESS_MAILBOX_WAKE:-}"
_SWITCH="${_SWITCH#"${_SWITCH%%[![:space:]]*}"}"; _SWITCH="${_SWITCH%"${_SWITCH##*[![:space:]]}"}"
case "$_SWITCH" in [Oo][Ff][Ff]|0|[Ff][Aa][Ll][Ss][Ee]|[Nn][Oo]|[Dd][Ii][Ss][Aa][Bb][Ll][Ee]|[Dd][Ii][Ss][Aa][Bb][Ll][Ee][Dd]) return 0 ;; esac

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
[ -n "$MBX" ] || return 0
[ -e "$MBX/wake/OFF" ] && return 0                      # `python tools/agent-mailbox.py wake off`
shopt -s nullglob
_SESSIONS=("$MBX"/sessions/*.json)
shopt -u nullglob
[ ${#_SESSIONS[@]} -gt 0 ] || return 0                  # no session has ever joined: nobody to wait for

_SELF="${BASH_SOURCE[0]//\\//}"
case "$_SELF" in */*) TOOLS_DIR="${_SELF%/*}" ;; *) TOOLS_DIR="." ;; esac
_CWD="$PWD"
ROOT=""
CDPATH= cd -- "$TOOLS_DIR/.." >/dev/null 2>&1 && ROOT="$PWD"
CDPATH= cd -- "$_CWD" >/dev/null 2>&1
[ -n "$ROOT" ] || return 0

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
[ -n "$PY" ] || return 0

# A native Windows Python needs the Windows spelling of the install (same conversion as the guard wrappers).
WS="$ROOT"
_MSYS=""
case "$OSTYPE" in msys*) _MSYS=1 ;; cygwin*) [ -e /usr/bin/msys-2.0.dll ] && _MSYS=1 ;; esac
case "$_MSYS:$ROOT" in
    1:/[a-zA-Z]/*) WS="${ROOT:1:1}"; WS="${WS^}:${ROOT:2}" ;;
    1:/[a-zA-Z])   WS="${ROOT:1:1}"; WS="${WS^}:/" ;;
    1:/*)          WS="$(CDPATH= cd -- "$ROOT" 2>/dev/null && pwd -W 2>/dev/null)" ;;
esac
[ -n "$WS" ] || return 0

# Python is started directly by this shell: the waiter finds its session through its own parent processes.
CODE=0
LINE="$("$PY" -B "$WS/tools/modding_harness/mailbox.py" wait 2>/dev/null <<<"$INPUT")" || CODE=$?
LINE="${LINE%%$'\n'*}"                                # the core writes one line; never more than one goes on
if [ "$CODE" -eq 10 ]; then
    case "$LINE" in MAILBOX:*) printf '%s\n' "$LINE" >&2; return 10 ;; esac
fi
return 0
}
main; exit $?
