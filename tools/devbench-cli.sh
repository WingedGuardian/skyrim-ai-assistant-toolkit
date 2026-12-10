#!/bin/bash
# devbench-cli.sh -- talk to a RUNNING Skyrim via alandtse's DevBench SKSE plugin.
#
# DevBench (Nexus SE 181326) runs a localhost REST+MCP server inside the live game, so Claude can
# inspect state, run console commands AND READ THEIR OUTPUT, call Papyrus functions, and drive
# scripted scenarios -- instead of you hand-testing and reporting back.
#
# NOT bundled: install DevBench yourself from Nexus (GPL-3.0). This wrapper just drives its REST API.
#
# The game must be RUNNING with a save loaded. When it isn't, the port is dead and every call here
# fails fast with a clear message -- fall back to the offline tools (xelib/Spriggit/ReSaver).
#
# Usage:
#   bash tools/devbench-cli.sh ping                       # server self-test (NOT proof of liveness)
#   bash tools/devbench-cli.sh alive                      # is the GAME running / paused / hung?
#   bash tools/devbench-cli.sh health                     # raw off-thread liveness+identity probe
#   bash tools/devbench-cli.sh state                      # {plugin,version,vr,playerLoaded,frame,pid,port,exe}
#   bash tools/devbench-cli.sh inspect vm                 # kinds: state health vm scene mods player
#                                                         #        inventory quests effects refs
#   bash tools/devbench-cli.sh exec "player.getav health" # console exec + capture + read output
#   bash tools/devbench-cli.sh call Utility GetCurrentGameTime
#   bash tools/devbench-cli.sh call Actor IsInCombat '[]' '{"form":"0x14"}'
#   bash tools/devbench-cli.sh tool menu '{"action":"accept"}'   # raw escape hatch: any tool, any JSON
#   bash tools/devbench-cli.sh safe                       # is it safe to ACT right now? (SAFE / UNSAFE: why)
#   bash tools/devbench-cli.sh describe Actor             # a script's functions and their parameters
#   bash tools/devbench-cli.sh notify "text"              # a HUD notification in the game
#   bash tools/devbench-cli.sh tools                      # the tools this DevBench offers
#
# exec, call, notify and tool (except read-only inspect/ping/capture) first run `safe` and refuse with
# exit 7 (unsafe NOW: wait and retry) while a load is in progress, frames are not advancing (paused, or a load or
# save holding the main thread), main-thread tasks are queued, any menu is open or the player is in a kill
# move. Exit 4 stays DevBench's 400 (bad arguments: a retry will not help); exit 1 means DevBench did not answer
# at all (the game is not running with a save loaded: retrying will not help either).
# Override deliberately with --force right after the command (or DEVBENCH_FORCE=1).
#
# Port: read from Data/SKSE/Plugins/devbench/runtime.json when present, else the per-runtime default
# (VR 8921, SE/AE 8920). Override with DEVBENCH_PORT=nnnn.
# On VR, blockedBy reports open menus. Some console and Papyrus operations work with
# those menus open. Verify the specific effect in-game. See KNOWLEDGEBASE.md.

set -u
# Every command here pipes the HTTP helper into a formatter; without pipefail a dead server (-> 1)
# would be masked by the formatter's 0 and the caller would think the call succeeded.
set -o pipefail

# This script lives in <game root>/tools, so where you run it from cannot pick the wrong game (it used to pick port 8920).
GAME_DIR="${GAME_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
RUNTIME_JSON="$GAME_DIR/Data/SKSE/Plugins/devbench/runtime.json"
TIMEOUT="${DEVBENCH_TIMEOUT:-15}"

command -v curl >/dev/null 2>&1 || { echo "ERROR: curl not found." >&2; exit 1; }
HAVE_JQ=0; command -v jq >/dev/null 2>&1 && HAVE_JQ=1

# --- Resolve the port -------------------------------------------------------
resolve_port() {
    if [ -n "${DEVBENCH_PORT:-}" ]; then echo "$DEVBENCH_PORT"; return; fi
    # DevBench writes the port it actually bound here (it iterates if the default was taken).
    if [ -f "$RUNTIME_JSON" ]; then
        p=$(sed -n 's/.*"port"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p' "$RUNTIME_JSON" 2>/dev/null | head -n 1)
        [ -n "$p" ] && { echo "$p"; return; }
    fi
    # Fall back to the deterministic per-runtime default.
    [ -f "$GAME_DIR/SkyrimVR.exe" ] && { echo 8921; return; }
    echo 8920
}
PORT="$(resolve_port)"
BASE="http://127.0.0.1:$PORT"

pretty() { if [ "$HAVE_JQ" -eq 1 ]; then jq . 2>/dev/null || cat; else cat; fi; }

dead_port() {
    echo "ERROR: no response from DevBench on port $PORT." >&2
    echo "  The game must be RUNNING with a save loaded. VR: with a headset, or headless" >&2
    echo "  through tools/vr-headless.sh. SE/AE: with the user's approval, start it with" >&2
    echo "  python tools/skyrim-launch.py run --owner NAME --queue, then check that skse64.log" >&2
    echo "  shows the DevBench plugin loaded (python tools/skse-load-status.py devbench)." >&2
    echo "  If it IS running, check the bound port in" >&2
    echo "  Data/SKSE/Plugins/devbench/runtime.json or set DEVBENCH_PORT." >&2
}

# --- HTTP ------------------------------------------------------------------
# Status-aware, because DevBench's failure modes are NOT all "port dead":
#   504 = the main thread didn't run the task in time (busy load / stalled). The server is fine.
#   400 = bad arguments (since 1.11.0 arg-type errors are 400, not 500).
# Treating those as success -- or as a dead port -- sends you debugging the wrong thing.
HTTP_STATUS=""
http() { # $1=METHOD  $2=path  $3=json body (POST only)  -> body on stdout
    local out rc body
    body="${3:-}"; [ -n "$body" ] || body='{}'
    if [ "$1" = "GET" ]; then
        out=$(curl -s -w $'\n%{http_code}' --max-time "$TIMEOUT" "$BASE$2" 2>/dev/null); rc=$?
    else
        out=$(curl -s -w $'\n%{http_code}' --max-time "$TIMEOUT" -X POST "$BASE$2" \
                  -H "Content-Type: application/json" -d "$body" 2>/dev/null); rc=$?
    fi
    if [ $rc -ne 0 ]; then HTTP_STATUS=""; dead_port; return 1; fi
    HTTP_STATUS="${out##*$'\n'}"
    printf '%s' "${out%$'\n'*}"
    case "$HTTP_STATUS" in
        2*) return 0 ;;
        504) echo "ERROR: 504 -- the game's MAIN THREAD did not run the task in time." >&2
             echo "  The server is alive; the game is busy (loading/shader compile) or hung." >&2
             echo "  Run 'devbench-cli.sh alive' -- it probes OFF the main thread and still answers." >&2
             return 3 ;;
        400) echo "ERROR: 400 -- DevBench rejected the arguments (bad type/shape)." >&2; return 4 ;;
        404) return 5 ;;
        *)   echo "ERROR: HTTP $HTTP_STATUS from DevBench." >&2; return 6 ;;
    esac
}
post() { http POST "/api/tool/$1" "${2:-}"; }

jstr() { # $1 as the inside of a JSON string, for the no-jq path (review 2026-12-08: `exec 'help "Foo" 4'`
    # sent broken JSON without jq): backslash and double quote escaped, tab and newline written as escapes
    local s=$1 bs='\' q='"'
    s=${s//"$bs"/"$bs$bs"}
    s=${s//"$q"/"$bs$q"}
    s=${s//$'\t'/"${bs}t"}
    s=${s//$'\n'/"${bs}n"}
    s=${s//$'\r'/}
    # Any other control character is invalid inside a JSON string: drop it (review 2026-12-09).
    s=$(printf '%s' "$s" | tr -d '\000-\010\013\014\016-\037')
    printf '%s' "$s"
}

jget() { # $1 = jq-style path (.frame). Works without jq, best-effort: numbers, strings, bools.
    # `$1 // empty` would swallow a legitimate `false` (vr on an SE install) -- test null explicitly.
    if [ "$HAVE_JQ" -eq 1 ]; then jq -r "if $1 == null then empty else $1 end" 2>/dev/null; return; fi
    local k="${1##*.}"
    sed -n "s/.*\"$k\"[[:space:]]*:[[:space:]]*\"\{0,1\}\([^,\"}]*\)\"\{0,1\}.*/\1/p" | head -1
}

# Pre-1.11.0 DevBench has no /api/health. Fall back to the old (worse) main-thread frame diff:
# it cannot distinguish "hung" from "server down", because the probe itself blocks on the very
# thread that is hung -- which is exactly why /api/health exists. Upgrade if you land here.
legacy_alive() {
    echo "NOTE: this DevBench predates /api/health (1.11.0+). Falling back to the main-thread" >&2
    echo "  frame diff, which cannot tell a hang from a dead port. Consider updating DevBench." >&2
    local f1 f2
    f1=$(post inspect '{"kind":"state"}' | jget '.frame') || return 1
    sleep 1
    f2=$(post inspect '{"kind":"state"}' | jget '.frame') || return 1
    if [ -z "$f1" ] || [ -z "$f2" ]; then
        echo "UNKNOWN: could not read frame counter (is a save loaded?)"; return 1
    fi
    if [ "$f1" != "$f2" ]; then echo "RUNNING  (frame $f1 -> $f2)"; return 0; fi
    echo "NOT ADVANCING (frame stuck at $f1) -- game is paused (menu) or hung."
    return 2
}

# --- Is it safe to ACT on the game right now? -------------------------------
# A console command or Papyrus call landing mid-load, mid-save or during a kill move is how a live
# session gets wedged (this install once hung on a save queued from here). Reads stay ungated.
safe_check() {
    local h1 h2 rc f1 f2 pend life st blocked km ret
    h1=$(http GET /api/health); rc=$?
    [ $rc -eq 5 ] && { echo "UNSAFE: this DevBench predates /api/health, so safety cannot be checked"; return 7; }
    # 1 = DevBench did not answer (no game): the caller exits 1. Anything else (504 busy, HTTP error) is 7: unsafe now.
    [ $rc -eq 0 ] || { [ $rc -eq 1 ] && return 1; return 7; }
    sleep 0.5
    h2=$(http GET /api/health) || { rc=$?; [ $rc -eq 1 ] && return 1; return 7; }
    f1=$(printf '%s' "$h1" | jget '.frame'); f2=$(printf '%s' "$h2" | jget '.frame')
    pend=$(printf '%s' "$h2" | jget '.pendingTasks'); life=$(printf '%s' "$h2" | jget '.lastLifecycle')
    [ -n "$f2" ] || { echo "UNSAFE: /api/health carried no frame counter"; return 7; }
    [ "${f2#-}" = "$f2" ] || { echo "UNSAFE: no save loaded (frame $f2)"; return 7; }
    [ "$life" = "preLoadGame" ] && { echo "UNSAFE: a load is in progress (last lifecycle preLoadGame)"; return 7; }
    [ "$f1" != "$f2" ] || { echo "UNSAFE: frames are not advancing ($f2): paused, loading or saving"; return 7; }
    [ "${pend:-0}" = "0" ] || { echo "UNSAFE: the main thread has $pend task(s) queued"; return 7; }
    st=$(post inspect '{"kind":"state"}') || { rc=$?; [ $rc -eq 1 ] && return 1; return 7; }
    if [ "$HAVE_JQ" -eq 1 ]; then
        blocked=$(printf '%s' "$st" | jq -r '[.blockedBy[]?.name] | join(", ")' 2>/dev/null)
    else
        blocked=$(printf '%s' "$st" | tr -d '\n' | sed -n 's/.*"blockedBy"[[:space:]]*:[[:space:]]*\[[^]]*"name"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')
    fi
    # Every menu DevBench reports in blockedBy refuses (Journal, inventory and quick menu included): a write that
    # is known to work with one open goes through --force, after checking the effect in game.
    [ -z "$blocked" ] || { echo "UNSAFE: a menu is open ($blocked); --force if this write is known to work with it open"; return 7; }
    km=$(post papyrus '{"action":"call","script":"Actor","function":"IsInKillMove","args":[],"self":{"form":"0x14"}}') || { rc=$?; [ $rc -eq 1 ] && return 1; return 7; }
    ret=$(printf '%s' "$km" | jget '.returned')
    [ "$ret" = "true" ] && { echo "UNSAFE: the player is in a kill move"; return 7; }
    [ "$ret" = "false" ] || { echo "UNSAFE: the kill-move check gave no answer"; return 7; }
    echo "SAFE (frame $f1 -> $f2, nothing queued, no menu open, no kill move)"
}

# Writes refuse unless safe; --force (or DEVBENCH_FORCE=1) is a deliberate, visible override.
gate() {
    [ "$FORCE" -eq 1 ] && { echo "NOTE: --force: safety check skipped" >&2; return 0; }
    local out rc
    out=$(safe_check); rc=$?
    [ $rc -eq 0 ] && return 0
    [ -n "$out" ] && echo "$out" >&2
    # No answer at all is not "wait and retry": the game is not running (dead_port said so). Exit 1 as before 4.5.0.
    [ $rc -eq 1 ] && exit 1
    echo "  refusing to act; retry when \`devbench-cli.sh safe\` says SAFE, or pass --force deliberately" >&2
    exit 7
}

CMD="${1:-}"; shift 2>/dev/null || true
FORCE=0; [ "${DEVBENCH_FORCE:-0}" = "1" ] && FORCE=1
[ "${1:-}" = "--force" ] && { FORCE=1; shift; }

case "$CMD" in
  ping)
      # Self-test of the HTTP layer only. It answers from a hung game -- use `alive` for liveness.
      post ping '{}' | pretty ;;

  health)
      http GET /api/health | pretty ;;

  alive)
      # HARD-WON: `ping` proves only that the HTTP thread is alive -- it runs on a SEPARATE thread
      # from the game, so a deadlocked game still answers it.
      #
      # DevBench 1.11.0+ answers `GET /api/health` OFF the main thread (no RunAndWait), so unlike
      # every tool call it keeps replying while the main thread is stuck -- which is precisely when
      # you need an answer. It returns liveness (frame, lastTaskFrame, pendingTasks) AND instance
      # identity (pid, port, exe, vr) in one shot, so a client pinned to the wrong port of two
      # running instances sees the misattach here rather than debugging phantom results for an hour.
      # NB: http() runs in a command substitution (a subshell), so HTTP_STATUS does NOT propagate
      # back here -- the RETURN CODE is the contract. 5 = 404 = this DevBench predates /api/health.
      h1=$(http GET /api/health); rc=$?
      [ $rc -eq 5 ] && { legacy_alive; exit $?; }
      [ $rc -eq 0 ] || exit 1
      sleep 1
      h2=$(http GET /api/health) || exit 1

      f1=$(printf '%s' "$h1" | jget '.frame')
      f2=$(printf '%s' "$h2" | jget '.frame')
      t1=$(printf '%s' "$h1" | jget '.lastTaskFrame')
      t2=$(printf '%s' "$h2" | jget '.lastTaskFrame')
      pend=$(printf '%s' "$h2" | jget '.pendingTasks')
      pid=$(printf '%s' "$h2" | jget '.pid')
      exe=$(printf '%s' "$h2" | jget '.exe')
      isvr=$(printf '%s' "$h2" | jget '.vr')
      echo "instance: pid=${pid:-?}  exe=${exe:-?}  vr=${isvr:-?}  port=$PORT"

      if [ -z "$f2" ]; then
          echo "UNKNOWN: /api/health answered but carried no frame counter."; exit 1
      fi
      # frame < 0 = the counter is unresolved: the server is up but the game is not in-game yet
      # (main menu / still loading). Nothing is wrong -- there is just nothing to drive yet.
      case "$f2" in -*)
          echo "NOT IN GAME (frame $f2) -- server is up, but no save is loaded yet."
          echo "  Load a save before driving state/console/papyrus tools."
          exit 3 ;;
      esac

      if [ "$f1" != "$f2" ]; then
          echo "RUNNING  (frame $f1 -> $f2, pendingTasks ${pend:-0})"
          exit 0
      fi

      # Frozen frame alone is NOT proof of a hang -- paused, console open, and loading all freeze it.
      # The discriminator is the main-thread TASK QUEUE: work queued but lastTaskFrame not advancing
      # means tasks aren't completing, i.e. genuinely starved.
      if [ "${pend:-0}" -gt 0 ] 2>/dev/null && [ "$t1" = "$t2" ]; then
          echo "HUNG/STARVED (frame stuck at $f1; pendingTasks $pend, lastTaskFrame stuck at $t1)"
          echo "  Main-thread tasks are queued but not completing. Tool calls will 504."
          echo "  Recovery is usually a force-kill of the game process."
          exit 2
      fi
      echo "NOT ADVANCING (frame stuck at $f1, pendingTasks ${pend:-0}) -- paused (menu/console open)"
      echo "  or mid-load. This is NOT proof of a hang; the task queue is draining normally."
      echo "  Direct DevBench reads, some console commands and Papyrus calls can work with menus open."
      echo "  Verify the specific operation. Papyrus OnUpdate and other game-time effects need gameplay."
      exit 2 ;;

  state)
      post inspect '{"kind":"state"}' | pretty ;;

  safe)
      safe_check ;;

  inspect)
      kind="${1:-state}"
      post inspect "{\"kind\":\"$kind\"}" | pretty ;;

  exec)
      # Console output capture is a two-step fence: exec with capture, then read the slice.
      [ $# -ge 1 ] || { echo "usage: devbench-cli.sh exec \"<console command>\"" >&2; exit 1; }
      gate
      cmd="$*"
      if [ "$HAVE_JQ" -eq 1 ]; then payload=$(jq -nc --arg c "$cmd" '{action:"exec",command:$c,capture:true}')
      else payload="{\"action\":\"exec\",\"command\":\"$(jstr "$cmd")\",\"capture\":true}"; fi
      post console "$payload" >/dev/null || exit 1
      sleep 1   # commands are queued on the game thread; they land on a later frame
      post console '{"action":"read"}' | pretty
      # NOTE: many commands (addmusic/removemusic/...) produce NO console output, so count:0 can be
      # genuine. On DevBench < 1.19 it was also what an empty capture buffer returned (fixed in 1.19, #96;
      # capture reworked again in 1.24, #117; 1.28, #130, also returns the lines from the exec call itself,
      # which `read` repeats) -- either way, judge the result by re-reading state.
      ;;

  call)
      # papyrus call: globals/native omit `self`; member functions pass it.
      [ $# -ge 2 ] || { echo "usage: devbench-cli.sh call <Script> <Function> [argsJson] [selfJson]" >&2; exit 1; }
      gate
      script="$1"; func="$2"; args="${3:-[]}"; slf="${4:-}"
      if [ -n "$slf" ]; then
          payload="{\"action\":\"call\",\"script\":\"$script\",\"function\":\"$func\",\"args\":$args,\"self\":$slf}"
      else
          payload="{\"action\":\"call\",\"script\":\"$script\",\"function\":\"$func\",\"args\":$args}"
      fi
      post papyrus "$payload" | pretty
      # NOTE: DevBench <= 1.24 padded omitted TRAILING optional params with neutral defaults (None/0/false/""),
      # so a short arg list silently no-opped reference ops (MoveTo/Disable/Kill). Since 1.25 (#118) only known
      # vanilla/SKSE defaults are filled and any other omitted param is refused with 400 (nothing runs):
      # pass every param explicitly, or send fillNeutral:true through `tool papyrus '{...}'` for the old padding.
      ;;

  describe)
      [ $# -ge 1 ] || { echo "usage: devbench-cli.sh describe <Script>" >&2; exit 1; }
      post papyrus "{\"action\":\"describe\",\"script\":\"$1\"}" | pretty ;;

  notify)
      # HUD narration -- the user cannot see this chat while in the headset. Narrate live tests
      # in-game so the whole sequence is self-explaining.
      [ $# -ge 1 ] || { echo "usage: devbench-cli.sh notify \"text\"" >&2; exit 1; }
      gate
      if [ "$HAVE_JQ" -eq 1 ]; then payload=$(jq -nc --arg t "$*" '{action:"call",script:"Debug",function:"Notification",args:[$t]}')
      else payload="{\"action\":\"call\",\"script\":\"Debug\",\"function\":\"Notification\",\"args\":[\"$(jstr "$*")\"]}"; fi
      post papyrus "$payload" | pretty ;;

  tool)
      [ $# -ge 1 ] || { echo "usage: devbench-cli.sh tool <name> [json]" >&2; exit 1; }
      case "$1" in inspect|ping|capture) ;; *) gate ;; esac
      post "$1" "${2:-}" | pretty ;;

  tools)
      http GET /api/tools | pretty ;;

  port)
      echo "$PORT" ;;

  ""|-h|--help|help)
      awk 'NR == 1 { next } /^#/ { sub(/^# ?/, ""); print; next } { exit }' "$0" ;;

  *)
      echo "Unknown command: $CMD" >&2
      echo "Try: ping | alive | health | state | safe | inspect <kind> | exec | call | describe | notify | tool | tools | port" >&2
      exit 1 ;;
esac
