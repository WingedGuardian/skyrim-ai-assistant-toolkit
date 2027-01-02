#!/bin/bash
# Generate SHA256 checksums for critical game files
# Run manually to create a baseline snapshot for drift detection
#
# Usage: bash scripts/generate-baseline.sh            writes .claude/baseline_checksums.txt
#        bash scripts/generate-baseline.sh --stdout   prints the same text and leaves the baseline alone
#
# SETUP: GAME_DIR is the game folder (default: the current folder). CONFIG_DIR (the INIs) and LOADORDER_DIR
# (plugins.txt / loadorder.txt) default to the per-game folder the game in GAME_DIR writes: SkyrimVR.exe ->
# "Skyrim VR"; SkyrimSE.exe (SE and AE) -> the first existing of "Skyrim Special Edition", "... GOG", "... EPIC", "... MS".
# With neither exe (or both) the runtime is unknown: every name is tried, VR first, and a choice between two
# existing folders is reported. Set CONFIG_DIR / LOADORDER_DIR to override.

GAME_DIR="${GAME_DIR:-$(pwd)}"
if [ -f "$GAME_DIR/SkyrimVR.exe" ] && [ ! -f "$GAME_DIR/SkyrimSE.exe" ]; then
    GAME_NAMES=("Skyrim VR")
elif [ -f "$GAME_DIR/SkyrimSE.exe" ] && [ ! -f "$GAME_DIR/SkyrimVR.exe" ]; then
    GAME_NAMES=("Skyrim Special Edition" "Skyrim Special Edition GOG" "Skyrim Special Edition EPIC"
                "Skyrim Special Edition MS")
else
    GAME_NAMES=("Skyrim VR" "Skyrim Special Edition" "Skyrim Special Edition GOG" "Skyrim Special Edition EPIC"
                "Skyrim Special Edition MS" "Skyrim")
fi

# The first existing $1/<name> (the first name when none exists); a second existing one is reported on stderr.
pick_game_dir() {
    local found="" name
    for name in "${GAME_NAMES[@]}"; do
        [ -d "$1/$name" ] || continue
        if [ -z "$found" ]; then found="$1/$name"
        else echo "WARNING: $1/$name also exists; using $found (set $2 to choose)" >&2
        fi
    done
    echo "${found:-$1/${GAME_NAMES[0]}}"
}

LOCAL_DIR="${LOCALAPPDATA:-$HOME/AppData/Local}"
if [ -n "${LOCALAPPDATA:-}" ] && command -v cygpath >/dev/null 2>&1; then
    LOCAL_DIR=$(cygpath -u "$LOCALAPPDATA")
fi
CONFIG_DIR="${CONFIG_DIR:-$(pick_game_dir "$HOME/Documents/My Games" CONFIG_DIR)}"
LOADORDER_DIR="${LOADORDER_DIR:-$(pick_game_dir "$LOCAL_DIR" LOADORDER_DIR)}"
OUTPUT="$GAME_DIR/.claude/baseline_checksums.txt"
STDOUT=
if [ "${1:-}" = "--stdout" ]; then
    STDOUT=1
    OUTPUT=$(mktemp) || exit 1       # /dev/stdout cannot be reopened for writing when stdout is a Windows pipe
    trap 'rm -f "$OUTPUT"' EXIT
fi

{
    echo "Generating baseline checksums..."
    echo "Game dir:   $GAME_DIR"
    echo "Config dir: $CONFIG_DIR"
    echo "Load order: $LOADORDER_DIR"
    echo ""
} >&2

echo "# Baseline checksums generated $(date '+%Y-%m-%d %H:%M:%S')" > "$OUTPUT"
echo "# Compare with: diff <(bash scripts/generate-baseline.sh --stdout) .claude/baseline_checksums.txt" >> "$OUTPUT"
echo "" >> "$OUTPUT"

# INI configs
echo "## INI Configs" >> "$OUTPUT"
for f in "$CONFIG_DIR"/*.ini; do
    [ -f "$f" ] && sha256sum "$f" >> "$OUTPUT"
done

# SKSE plugin configs
echo "" >> "$OUTPUT"
echo "## SKSE Plugin Configs" >> "$OUTPUT"
find "$GAME_DIR/Data/SKSE/Plugins" -maxdepth 1 -name "*.ini" -exec sha256sum {} \; >> "$OUTPUT" 2>/dev/null

# ESP/ESM files (just the ones in Data/ root, not BSA contents)
echo "" >> "$OUTPUT"
echo "## Plugin Files (ESP/ESM/ESL)" >> "$OUTPUT"
find "$GAME_DIR/Data" -maxdepth 1 \( -name "*.esp" -o -name "*.esm" -o -name "*.esl" \) -exec sha256sum {} \; >> "$OUTPUT" 2>/dev/null

# Load order files
echo "" >> "$OUTPUT"
echo "## Load Order Files" >> "$OUTPUT"
[ -f "$LOADORDER_DIR/loadorder.txt" ] && sha256sum "$LOADORDER_DIR/loadorder.txt" >> "$OUTPUT"
[ -f "$LOADORDER_DIR/plugins.txt" ] && sha256sum "$LOADORDER_DIR/plugins.txt" >> "$OUTPUT"

# Project files
echo "" >> "$OUTPUT"
echo "## Project Files" >> "$OUTPUT"
sha256sum "$GAME_DIR/CLAUDE.md" >> "$OUTPUT" 2>/dev/null
sha256sum "$GAME_DIR/KNOWLEDGEBASE.md" >> "$OUTPUT" 2>/dev/null

if [ -n "$STDOUT" ]; then
    cat "$OUTPUT"
    exit 0
fi
LINES=$(wc -l < "$OUTPUT")
echo "Baseline written to $OUTPUT ($LINES lines)"
echo "To compare against the current state, use --stdout: running without it replaces this baseline."
