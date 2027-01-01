// Shared helper: load this install's REAL active plugin list into xelib.
//
// Why this exists: xelib runs in SSE mode (GM_SSE) and therefore reads its load order from the
// *SSE* plugins.txt (...\AppData\Local\Skyrim Special Edition\plugins.txt). On a Skyrim VR install
// that file usually does NOT exist -- the real load order lives at the VR path
// (...\AppData\Local\Skyrim VR\plugins.txt). With no SSE plugins.txt, xelib's default/smartLoad path
// finds no load order and the loader fails SILENTLY (empty exception). Passing the active list
// explicitly fixes it, and never goes stale even when a mod manager rewrites plugins.txt.
//
// Usage:
//   const xelib = require('xeditlib');
//   const { loadActive } = require('./active-plugins');
//   xelib.init(); xelib.setLanguage('English');
//   xelib.setGamePath(process.env.GAME_ROOT || 'C:\\path\\to\\your\\Skyrim\\');
//   xelib.setGameMode(xelib.GM_SSE);
//   loadActive(xelib);            // reads your plugins.txt, loads everything
//   xelib.waitForLoader().then(() => { ... });
const fs = require('fs');
const path = require('path');

// Candidate per-game folders under %LOCALAPPDATA%. gameFolders() orders them by the runtime the game folder
// holds (SkyrimSE.exe: SE/AE first, Steam then GOG, Epic, Game Pass; SkyrimVR.exe: VR first); this order, VR first,
// is only the fallback when that runtime is unknown. LE falls through last.
// Mirrors tools/skyguard/paths.py GAME_FOLDERS / game_folders(); tests/fixtures/paths_precedence.json holds the
// two together.
const GAME_FOLDERS = ['Skyrim VR', 'Skyrim Special Edition', 'Skyrim Special Edition GOG',
    'Skyrim Special Edition EPIC',
    'Skyrim Special Edition MS', 'Skyrim'];
const SE_FOLDERS = GAME_FOLDERS.filter(g => g.startsWith('Skyrim Special Edition'));
const TOOLKIT_ROOT = path.resolve(__dirname, '../..');

// 'vr' (SkyrimVR.exe), 'se' (SkyrimSE.exe, SE and AE alike) or '' when neither or both: unknown, never a guess.
function runtimeOf(gameRoot) {
    if (!gameRoot) return '';
    const has = exe => { try { return fs.statSync(path.join(gameRoot, exe)).isFile(); } catch (e) { return false; } };
    const vr = has('SkyrimVR.exe'), se = has('SkyrimSE.exe');
    return vr && !se ? 'vr' : se && !vr ? 'se' : '';
}

function gameFolders(runtime) {
    return runtime === 'se' ? SE_FOLDERS : GAME_FOLDERS;   // SE never falls back to VR's folder (4.5.0 review S2)
}

// The game folder whose runtime orders the probe: $SKYRIM_GAME_ROOT > the paths file > the toolkit folder.
function configuredGameRoot() {
    if (process.env.SKYRIM_GAME_ROOT) return process.env.SKYRIM_GAME_ROOT;
    let value = '';
    try { value = configuredValue('SKYRIM_GAME_ROOT'); } catch (e) { /* unreadable == not configured */ }
    return value || TOOLKIT_ROOT;
}

function localAppData() {
    return process.env.LOCALAPPDATA
        || path.join(process.env.USERPROFILE || '', 'AppData', 'Local');
}

// Which plugins.txt files actually exist, and which one wins.
//
// Returns { chosen, others }. `others` matters: more than one of these files can exist on the
// same machine, and when they disagree the loser is usually a STALE copy left by a different
// launcher or a past install. Picking silently is the danger -- a stale file does not make the
// loader fail, it makes it succeed with a complete, plausible, wrong load order, and every
// answer computed from that order is then confidently wrong. Reporting the rivals is what lets
// the caller say so out loud.
function findPluginsTxt(base = localAppData(), games = gameFolders(runtimeOf(configuredGameRoot()))) {
    const existing = [];
    for (const game of games) {
        const p = path.join(base, game, 'plugins.txt');
        try { if (fs.existsSync(p)) existing.push(p); } catch (e) { /* unreadable == absent */ }
    }
    // Fall back to the VR path even when nothing exists, so the error names a real location.
    if (!existing.length) {
        return { chosen: path.join(base, games[0], 'plugins.txt'), others: [] };
    }
    return { chosen: existing[0], others: existing.slice(1) };
}

// Resolve the plugins.txt to read. Override with $PLUGINS_TXT; otherwise probe (see above).
// An EXPLICIT `base` means "probe this folder": it beats SKYRIM_LOADORDER_DIR and setup's
// skyrim-paths.env, which only replace the default LOCALAPPDATA guess.
function defaultPluginsTxt(base, gameRoot) {
    if (process.env.PLUGINS_TXT) return process.env.PLUGINS_TXT;
    if (base === undefined) {
        const configured = process.env.SKYRIM_LOADORDER_DIR || configuredLoadOrder();
        if (configured) return path.join(configured, 'plugins.txt');
        base = localAppData();
    }
    const { chosen, others } = findPluginsTxt(base, gameFolders(runtimeOf(gameRoot ?? configuredGameRoot())));
    if (others.length) {
        console.warn([
            '[active-plugins] more than one plugins.txt exists; using:',
            '  ' + chosen,
            ...others.map(o => '  ignoring: ' + o),
            '  They can disagree, and the stale one loads without complaint --',
            '  a wrong load order that never errors. If the wrong file won, set',
            '  PLUGINS_TXT to the one your game actually uses (or SKYRIM_GAME_ROOT, so the',
            "  game's runtime picks).",
        ].join('\n'));
    }
    return chosen;
}

// Read setup's assignments as DATA, never by spawning/sourcing a shell. Supports its
// single-quoted values, including the '\'' spelling used for an embedded apostrophe,
// and the double-quoted values used by earlier versions of setup.
function configuredLoadOrder() {
    const result = configuredValue('SKYRIM_LOADORDER_DIR');
    if (result && !path.isAbsolute(result)) throw new Error('Invalid load-order root in ' + configuredFile());
    return result;
}

function configuredFile() {
    const root = TOOLKIT_ROOT;
    const candidates = process.env.SKYRIM_PATHS_FILE ? [process.env.SKYRIM_PATHS_FILE]
        : [path.join(root, 'skyrim-paths.env'), path.join(root, '.claude', 'skyrim-paths.env')];
    const file = candidates.find(p => fs.existsSync(p));
    if (!file && process.env.SKYRIM_PATHS_FILE) throw new Error('Configured paths file is missing: ' + process.env.SKYRIM_PATHS_FILE);
    return file || '';
}

// The first assignment of `key` in setup's paths file, '' when none.
function configuredValue(key) {
    const file = configuredFile();
    if (!file) return '';
    for (const line of fs.readFileSync(file, 'utf8').split(/\r?\n/)) {
        const match = line.match(new RegExp('^\\s*' + key + '\\s*=(.*)$'));
        if (!match) continue;
        const raw = match[1].trim();
        let result = '', i = 0;
        while (i < raw.length) {
            if (raw[i] === "'") {
                const end = raw.indexOf("'", i + 1);
                if (end < 0) throw new Error('Malformed ' + key + ' in ' + file);
                result += raw.slice(i + 1, end); i = end + 1;
            } else if (raw[i] === '"') {
                i++;
                while (i < raw.length && raw[i] !== '"') {
                    const ch = raw[i++];
                    if (ch === '$' || ch === '`') {
                        throw new Error('Shell expansion in ' + key + ' in ' + file);
                    }
                    if (ch === '\\' && i < raw.length && ('"\\$' + '`').includes(raw[i])) {
                        result += raw[i++];
                    } else {
                        result += ch;
                    }
                }
                if (i === raw.length) throw new Error('Malformed ' + key + ' in ' + file);
                i++;
            } else if (raw[i] === '\\' && i + 1 < raw.length) {
                result += raw[i + 1]; i += 2;
            } else {
                throw new Error('Expected setup-generated quoted path in ' + file);
            }
        }
        if (!result) throw new Error('Invalid ' + key + ' in ' + file);
        return result;
    }
    return '';
}

function readActivePlugins(pluginsTxt = defaultPluginsTxt()) {
    // A UTF-8 BOM would make line 1 start with U+FEFF, not '*', silently dropping the first active plugin --
    // a plausible, wrong load order (review L5 F9; House Carl's order.parse_plugins already strips it).
    const txt = fs.readFileSync(pluginsTxt, 'utf8').replace(/^\uFEFF/, '');
    return txt.split(/\r?\n/)
        .filter(l => l.startsWith('*'))   // '*' marks an active plugin
        .map(l => l.slice(1).trim())
        .filter(Boolean);
}

// Load the active list explicitly (bypasses a missing SSE plugins.txt).
// smartLoad=true pulls masters in correct order.
function loadActive(xelib, { smartLoad = true, buildRefs = false, pluginsTxt = defaultPluginsTxt() } = {}) {
    const active = readActivePlugins(pluginsTxt);
    xelib.loadPlugins(active.join('\n'), smartLoad, buildRefs);
    return active;
}

module.exports = {
    readActivePlugins, loadActive, defaultPluginsTxt, findPluginsTxt, gameFolders, runtimeOf,
    configuredGameRoot, configuredValue,
};
