// skyrim-winner -- "which plugin actually wins this record?"
//
// Load the authoritative active set, then rank xEdit's override records in
// runtime order. xEdit's file ordinals are internal to its own loaded tree.
//
// Usage:
//   node tools/skyrim-winner.js winner    <formid> [plugin]
//   node tools/skyrim-winner.js chain     <formid> [plugin]
//   node tools/skyrim-winner.js conflicts <plugin>
//
// FormID accepts 0x0003418E / 0003418E / 3418E, or a qualified
// Plugin.esp:0003418E (the form tools/resaver-resolve-names.js uses). Anything
// else is REJECTED rather than sanitised -- silently stripping stray characters
// turns a typo into a different, real, wrong record and prints RESULT: OK.
//
// On Skyrim VR the engine order of Dawnguard, HearthFires and Dragonborn differs
// between installations. It is read from the newest SKSE co-save (or taken from
// SKYRIM_RUNTIME_ORDER) and named in the output. When neither shows it, an answer
// that rests on it is refused; every other answer is given as usual.
//
// [plugin] scopes the lookup to a file that CONTAINS the record (defining it or
// overriding it); masters are always searched either way.
//
// The game root is derived as the parent of tools/, so there is nothing to
// configure; set $GAME_ROOT to override. xelib is resolved from the npm
// package or from a local tools/xelib/xelib.js, whichever is installed.
//
// NOTE: node's own exit code is unreliable here -- koffi's DLL is still
// resident when stdio flushes, so it exits 127 on full success (CLAUDE.md #12).
// Judge the RESULT: line, or use skyrim-winner.sh which does it for you.

const fs = require('fs');
const path = require('path');
const { spawnSync } = require('child_process');
const { configuredGameRoot, configuredValue, defaultPluginsTxt, runtimeOf } = require('./xelib/active-plugins');

// The game root is the PARENT of tools/, so it needs no configuration and no
// per-machine path baked into the source. $GAME_ROOT overrides it when the tool
// lives elsewhere. Same contract as tools/resaver-resolve-names.js.
// XEditLib requires a TRAILING SEPARATOR here, and only sometimes says so:
// measured 2026-08-27, a game path without one makes the NEXT setGameMode()
// throw "SetGameMode failed" -- but only when setGamePath is called FIRST. Call
// it after setGameMode and the same unterminated path is tolerated and loads
// all 659 plugins, which is why the sibling tools never tripped over it. Do not
// rely on call order; terminate the path.
function ensureTrailingSep(dir) {
    const last = dir.slice(-1);
    // Both separator styles, on every platform: game paths are Windows paths
    // even when the test running against them is not.
    return (last === path.posix.sep || last === path.win32.sep) ? dir : dir + path.sep;
}

const UNKNOWN = '(unknown file)';

// xelib sits in one of two places depending on how the toolkit was installed:
// the npm package (the documented setup) or a local tools/xelib/xelib.js. Both
// are resolved LAZILY, so this file can be require()d -- and its argument
// parsing tested -- on a machine with neither koffi nor XEditLib.dll present.
let xelib = null;
let order, ranks;

function loadXelib() {
    if (xelib) return;
    const attempts = ['xeditlib', path.join(__dirname, 'xelib', 'xelib')];
    const errors = [];
    for (const spec of attempts) {
        try { xelib = require(spec); break; } catch (e) { errors.push(spec + ': ' + e.message); }
    }
    // die() flattens newlines -- the RESULT marker has to stay one line -- so
    // this is one actionable sentence, with Node's require-stack noise trimmed
    // off the resolver errors. Those still distinguish "not installed" from
    // "installed somewhere Node will not look".
    if (!xelib) {
        const brief = errors.map(e => e.split('Require stack')[0].trim()).join(' | ');
        die('xeditlib is not installed -- run "npm ci --ignore-scripts --no-audit --no-fund" (it installs the pinned xeditlib + koffi from package-lock.json) '
            + 'from the toolkit ROOT (every bundled script finds it by upward lookup). '
            + 'Tried: ' + brief);
    }
}

function die(msg) {
    // xelib's fail() appends its NUL-padded exception buffer and can contain
    // newlines. Both must go, or the RESULT marker is multi-line and the
    // wrapper's command substitution warns about null bytes.
    const flat = String(msg)
        .replace(/\0/g, '')
        .replace(/[\r\n]+/g, ' ')
        .replace(/\s+/g, ' ')
        .trim();
    console.log('RESULT: ERROR -- ' + flat);
    process.exit(1);
}

// --- input parsing, done BEFORE the 4s load so a typo fails instantly -------

function parseTarget(raw) {
    if (!raw) throw new Error('no FormID given');
    let plugin = null;
    let hex = String(raw).trim();

    const qualified = hex.match(/^(.+\.es[pml])\s*[:|]\s*(.+)$/i);
    if (qualified) {
        plugin = qualified[1];
        hex = qualified[2];
    }
    hex = hex.replace(/^0x/i, '');
    if (!/^[0-9a-fA-F]{1,8}$/.test(hex)) {
        throw new Error('unparseable FormID: "' + raw
            + '" -- expected hex, or Plugin.esp:HEX');
    }
    return { formID: parseInt(hex, 16), plugin };
}

// --------------------------------------------------------------------------

let command, arg1, arg2;
let target = null;

function parseArgv(argv) {
    [, , command, arg1, arg2] = argv;
    const COMMANDS = ['winner', 'chain', 'conflicts'];
    if (!command) die('usage: winner <formid> [plugin] | chain <formid> [plugin] | conflicts <plugin>');
    if (!COMMANDS.includes(command)) die('unknown command: ' + command);

    target = null;
    if (command !== 'conflicts') {
        try {
            target = parseTarget(arg1);
        } catch (e) {
            die(e.message);
        }
        if (arg2) target.plugin = arg2;   // an explicit arg wins over the qualified form
    } else if (!arg1) {
        die('conflicts needs a plugin name');
    }
}

// --- helpers that need a loaded tree ---------------------------------------

function fileNameOrThrow(handle) {
    return xelib.name(xelib.getElementFile(handle));
}

function fileName(handle) {
    try { return fileNameOrThrow(handle); } catch (e) { return UNKNOWN; }
}

function describe(rec) {
    let sig = '?', edid = '';
    try { sig = xelib.signature(rec); } catch (e) {}
    try { edid = xelib.getValue(rec, 'EDID'); } catch (e) {}
    return sig + (edid ? ' ' + edid : '');
}

function openFile(name) {
    // fileByName THROWS on a miss (it calls fail()); it does not return 0, so a
    // falsy-check after it would be dead code.
    try {
        return xelib.fileByName(name);
    } catch (e) {
        die('plugin not loaded: ' + name);
    }
}

// --------------------------------------------------------------------------

function resolveOrder(game) {
    const edition = runtimeOf(game);
    if (!edition) throw new Error('cannot identify Skyrim VR or SE/AE from the game executable');
    const plugins = path.resolve(defaultPluginsTxt(undefined, game));
    const args = [path.join(__dirname, 'skyrim-order.py'), edition.toUpperCase(), game, plugins];
    const profile = path.dirname(plugins);
    if (fs.existsSync(path.join(profile, 'modlist.txt'))) {
        const mods = process.env.SKYRIM_MO2_MODS || configuredValue('SKYRIM_MO2_MODS');
        const overwrite = process.env.SKYRIM_MO2_OVERWRITE || configuredValue('SKYRIM_MO2_OVERWRITE');
        if (!mods) throw new Error('MO2 profile selected but SKYRIM_MO2_MODS is unconfigured');
        args.push('--mo2-mods', mods);
        if (overwrite) args.push('--mo2-overwrite', overwrite);
    }
    // On Windows try the Python launcher before a python.exe that may be a Store alias.
    const interpreters = process.platform === 'win32' ? [['py', '-3'], ['python']] : [['python3'], ['python']];
    for (const [exe, ...flags] of interpreters) {
        const result = spawnSync(exe, [...flags, '-B', ...args], { encoding: 'utf8', windowsHide: true });
        if (result.error && result.error.code === 'ENOENT') continue;
        if (result.error) throw result.error;
        if (result.status !== 0) throw new Error(result.stderr.trim() || 'runtime order resolver failed');
        return JSON.parse(result.stdout);
    }
    throw new Error('Python 3 is required to resolve the runtime plugin order');
}

// Skyrim VR loads its DLC masters after Update.esm and before SkyrimVR.esm, in an order that differs between
// installations. When no co-save shows it, the resolver lists them in slots.uncertain, and slots.dlcProblem says why
// and what to do. Report which of them a chain holds when it holds two or more, and whether the winner is one of
// them (then the winner itself is unknown).
function unknownOrderIn(rows, slots) {
    const unknown = new Set((slots.uncertain || []).map(name => name.toLowerCase()));
    const among = rows.filter(name => unknown.has(name.toLowerCase()));
    if (among.length < 2) return { winner: false, chain: [] };
    return { winner: among.includes(rows.at(-1)), chain: among };
}

// The line that names the co-save an answer's DLC order was read from, or null when it was not read from one.
function dlcOrderLine(slots) {
    const seen = slots.dlcOrder;
    return seen ? '# DLC order ' + seen.order.join(', ') + ' as saved in ' + seen.save + ' on ' + seen.saved : null;
}

// What one command may report for one override chain: { winner }, { refuse: message } or, for conflicts,
// { undecided: true }. Only what rests on the unknown relative order of the VR DLC masters is withheld.
function answerFor(command, rows, slots) {
    const unknown = unknownOrderIn(rows, slots);
    if (command === 'chain' && unknown.chain.length) {
        return { refuse: 'the order of ' + unknown.chain.join(', ') + ' in this chain is not known on this install '
            + '(Skyrim VR DLC order varies); '
            + (unknown.winner ? '' : 'the winner, ' + rows.at(-1) + ', is certain (use winner); ')
            + slots.dlcProblem };
    }
    if (unknown.winner) {
        if (command === 'conflicts') return { undecided: true };
        return { refuse: 'which of ' + unknown.chain.join(', ') + ' wins this record is not known on this install '
            + '(Skyrim VR DLC order varies); ' + slots.dlcProblem };
    }
    return { winner: rows.at(-1) };
}

function runtimeTarget(formID, slots) {
    const index = formID >>> 24;
    if (index === 0xff) throw new Error('FF FormIDs are runtime-created and have no plugin origin');
    const light = index === 0xfe && slots.lightSupported;
    if (index === 0xfe && !light && !slots.full[index]) {
        throw new Error('FE FormID has no full slot and light-plugin support is unavailable');
    }
    const plugin = light ? slots.light[(formID >>> 12) & 0xfff] : slots.full[index];
    if (!plugin) throw new Error('FormID refers to an unset runtime plugin slot');
    if (!light && (slots.uncertain || []).some(name => name.toLowerCase() === plugin.toLowerCase())) {
        throw new Error('load index ' + index.toString(16).padStart(2, '0').toUpperCase() + ' is a Skyrim VR DLC '
            + 'slot whose engine order is not known on this install; name the record as Plugin.esp:LOCALID. '
            + 'Why: ' + slots.dlcProblem);
    }
    return { plugin, localID: formID & (light ? 0xfff : 0xffffff) };
}

function verifyLoaded(expected, loaded) {
    const names = new Set(loaded.map(name => name.toLowerCase()));
    if (loaded.length !== names.size || expected.length !== names.size
            || expected.some(name => !names.has(name.toLowerCase()))) {
        throw new Error('xEdit loaded a different plugin set from the current runtime order');
    }
}

function main(argv) {
    parseArgv(argv);
    const game = path.resolve(process.env.GAME_ROOT || configuredGameRoot());
    const t0 = Date.now();
    try {
        order = resolveOrder(game);
        ranks = new Map(order.names.map((name, i) => [name.toLowerCase(), i]));
        loadXelib();
        xelib.init();
        xelib.setLanguage('English');
        xelib.setGamePath(ensureTrailingSep(game));
        xelib.setGameMode(xelib.GM_SSE);
        xelib.clearMessages();
        // Supply the complete sequence. Disable smartLoad and useDummies.
        xelib.loadPlugins(order.names.join('\n'), false, false);
    } catch (e) {
        return die(e.message);
    }

    xelib.waitForLoader().then(() => {
        try {
            const loaded = xelib.getElements(0).map(file => {
                const name = xelib.name(file);
                xelib.release(file);
                return name;
            });
            verifyLoaded(order.names, loaded);
            console.log('# loaded ' + loaded.length + ' active plugins in '
                + ((Date.now() - t0) / 1000).toFixed(1) + 's (full order)');
            const dlcLine = dlcOrderLine(order);
            if (dlcLine) console.log(dlcLine);
            run();
        } catch (e) {
            die(e.message);
        }
    }, e => die('loader failed: ' + (e.message || '(empty message)')));
}

function findByLocalID(file, localID, originOnly = false) {
    const candidates = [];
    const own = [];
    for (const record of xelib.getRecords(file, '', !originOnly)) {
        // Native here means file-local encoding. Its high byte describes a master
        // position, independent of both the engine FormID and xEdit's global IDs.
        if ((xelib.getFormID(record, true) & 0xffffff) === localID) {
            candidates.push(record);
            if (!xelib.isOverride(record)) own.push(record);
        } else {
            xelib.release(record);
        }
    }
    const matching = own.length ? own : originOnly ? [] : candidates;
    const match = matching.length === 1 ? matching[0] : null;
    for (const record of candidates) {
        if (record !== match) xelib.release(record);
    }
    if (matching.length > 1) {
        throw new Error('ambiguous local FormID; qualify it with the defining plugin');
    }
    return match;
}

function run() {
    if (command === 'conflicts') return conflicts(arg1);

    const scoped = target.plugin && target.formID <= 0xffffff;
    const { plugin, localID } = scoped
        ? { plugin: target.plugin, localID: target.formID }
        : runtimeTarget(target.formID, order);
    const rec = findByLocalID(openFile(plugin), localID, !scoped);
    if (!rec) throw new Error('no record with local FormID 0x' + localID.toString(16) + ' in ' + plugin);
    if (!scoped && target.plugin
            && !overrideChain(rec).some(name => name.toLowerCase() === target.plugin.toLowerCase())) {
        throw new Error('runtime FormID does not occur in the specified plugin');
    }
    return command === 'winner' ? winner(rec) : chain(rec);
}

function baseRecord(rec) {
    return xelib.getMasterRecord(rec);
}

function rankChain(defining, overrides, position) {
    const rankOf = name => {
        const rank = position.get(name.toLowerCase());
        if (rank === undefined) throw new Error('override belongs to an unexpected file: ' + name);
        return rank;
    };
    const baseRank = rankOf(defining);
    const sorted = overrides.map(name => [name, rankOf(name)]).sort((a, b) => a[1] - b[1]);
    if (sorted.some((row, i) => row[1] <= (i ? sorted[i - 1][1] : baseRank))) {
        throw new Error('override chain is inconsistent with the current runtime order');
    }
    return [defining, ...sorted.map(([name]) => name)];
}

function overrideChain(base) {
    const defining = fileNameOrThrow(base);
    const overrides = xelib.getOverrides(base);
    try {
        return rankChain(defining, overrides.map(fileNameOrThrow), ranks);
    } finally {
        overrides.forEach(record => xelib.release(record));
    }
}

function winner(rec) {
    const base = baseRecord(rec);
    const rows = overrideChain(base);
    const answer = answerFor('winner', rows, order);
    if (answer.refuse) throw new Error(answer.refuse);
    console.log('record   : ' + describe(base));
    console.log('defined  : ' + rows[0]);
    console.log('overrides: ' + (rows.length - 1));
    console.log('WINNER   : ' + rows.at(-1));
    console.log('RESULT: OK');
}

function chain(rec) {
    const base = baseRecord(rec);
    const rows = overrideChain(base);
    const answer = answerFor('chain', rows, order);
    if (answer.refuse) throw new Error(answer.refuse);
    console.log('record   : ' + describe(base));
    console.log('chain    : ' + rows.length + ' entr' + (rows.length === 1 ? 'y' : 'ies'));
    rows.forEach((file, i) => {
        console.log('  ' + String(i).padStart(2) + '. ' + file + (i ? '  [overrides]' : '  [defines]')
            + (i === rows.length - 1 ? '   <-- WINS' : ''));
    });
    console.log('WINNER   : ' + rows.at(-1));
    console.log('RESULT: OK');
}

function conflicts(pluginArg) {
    const file = openFile(pluginArg);
    // Compare against xEdit's CANONICAL filename, not the string as typed.
    // fileByName resolves case-insensitively, so comparing the raw argument
    // reports every record as lost -- to the plugin itself.
    const canonical = fileName(file);
    if (canonical === UNKNOWN) die('could not resolve a canonical name for ' + pluginArg);

    const records = xelib.getRecords(file, '', true);
    let overridden = 0, checked = 0, unreadable = 0, undecided = 0;
    const losers = [];

    for (const r of records) {
        checked++;
        let rows;
        try {
            rows = overrideChain(baseRecord(r));
        } catch (e) {
            // A handle we cannot read is UNREADABLE, not a conflict. Counting it
            // as "lost to (unknown file)" is exactly the lie the denominator
            // below exists to prevent.
            unreadable++;
            continue;
        }
        const answer = answerFor('conflicts', rows, order);
        if (answer.undecided) {
            undecided++;
            continue;
        }
        const winFile = answer.winner;
        if (winFile !== canonical) {
            overridden++;
            if (losers.length < 40) losers.push([describe(r), winFile]);
        }
    }

    // Denominator before the finding, always.
    console.log('plugin      : ' + canonical);
    console.log('records     : ' + checked);
    console.log('unreadable  : ' + unreadable);
    // Printed even at zero, like every row of the denominator.
    console.log('undecided   : ' + undecided + ((order.uncertain || []).length
        ? ' (won by one of ' + order.uncertain.join(', ') + ', whose order is not known on this install: '
          + order.dlcProblem + ')' : ''));
    console.log('overridden  : ' + overridden + ' of ' + checked
        + ' (this plugin does NOT win these)');
    if (losers.length) {
        console.log('-- first ' + losers.length + ' --');
        for (const [what, who] of losers) console.log('  ' + what + '  ->  won by ' + who);
    }
    console.log('RESULT: OK');
}

if (require.main === module) main(process.argv);

// Exported for tests: the pure half needs no DLL, and the argument parsing is
// where a silently-sanitised typo would turn into a real, wrong record.
module.exports = { parseTarget, main, ensureTrailingSep, runtimeTarget, rankChain, verifyLoaded, unknownOrderIn, answerFor, dlcOrderLine };
