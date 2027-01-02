// Tests for the pure half of skyrim-winner.js -- argument parsing and game-path
// normalisation. Neither needs koffi or XEditLib.dll, which is the whole reason
// the xelib require was made lazy: before that, importing this file on a machine
// without the DLL threw, so none of this could be covered at all.
//
const test = require('node:test');
const assert = require('node:assert');
const path = require('node:path');

const { parseTarget, ensureTrailingSep, runtimeTarget, rankChain, verifyLoaded, unknownOrderIn, answerFor, dlcOrderLine } = require('./skyrim-winner.js');
const WHY = 'no co-save was found. Load the game and save once, or set SKYRIM_RUNTIME_ORDER';

test('a bare hex FormID parses', () => {
  assert.deepStrictEqual(parseTarget('0003418E'), { formID: 0x0003418E, plugin: null });
});

test('an 0x prefix is accepted', () => {
  assert.deepStrictEqual(parseTarget('0x0003418E'), { formID: 0x0003418E, plugin: null });
});

test('a short FormID is not zero-padded into a different record', () => {
  assert.deepStrictEqual(parseTarget('3418E'), { formID: 0x3418E, plugin: null });
});

test('a qualified Plugin.esp:HEX splits into plugin and id', () => {
  assert.deepStrictEqual(parseTarget('ShinsoJCE.esp:000871'),
    { formID: 0x871, plugin: 'ShinsoJCE.esp' });
});

test('a pipe separator works the same as a colon', () => {
  assert.deepStrictEqual(parseTarget('Skyrim.esm|0C367A'),
    { formID: 0x0C367A, plugin: 'Skyrim.esm' });
});

test('.esm and .esl are accepted, not just .esp', () => {
  assert.strictEqual(parseTarget('Dawnguard.esm:001234').plugin, 'Dawnguard.esm');
  assert.strictEqual(parseTarget('Tiny.esl:000801').plugin, 'Tiny.esl');
});

test('a malformed FormID is REJECTED, never sanitised into a valid one', () => {
  // The bug this guards: stripping the stray characters out of
  // "Shinso.esp/000843" leaves "esp000843", which parses as hex and names a
  // real -- and completely different -- record. The tool then prints
  // "RESULT: OK" for a lookup nobody asked for. A wrong answer delivered
  // confidently is worse than no answer.
  for (const bad of ['Shinso.esp/000843', 'not-hex', '000871!', 'Shinso.txt:0871', '']) {
    assert.throws(() => parseTarget(bad), /unparseable FormID|no FormID given/,
      `"${bad}" must be rejected rather than coerced`);
  }
});

test('a FormID longer than 8 hex digits is rejected', () => {
  assert.throws(() => parseTarget('0123456789'), /unparseable FormID/);
});

test('the game path is given a trailing separator when it lacks one', () => {
  // Measured on a live install: XEditLib throws "SetGameMode failed" on the
  // NEXT call when setGamePath got an unterminated path -- but only when the
  // path is set first. Set it after setGameMode and the same value is
  // tolerated, which is why sibling tools never tripped over it.
  assert.strictEqual(ensureTrailingSep('C:/Games/Skyrim'), 'C:/Games/Skyrim' + path.sep);
});

test('an already-terminated game path is left exactly as it is', () => {
  // Appending a second separator is its own bug, and the naive regex fix had it.
  assert.strictEqual(ensureTrailingSep('C:/Games/Skyrim/'), 'C:/Games/Skyrim/');
  const backslashed = 'C:' + String.fromCharCode(92) + 'Games' + String.fromCharCode(92);
  assert.strictEqual(ensureTrailingSep(backslashed), backslashed);
});

test('full and FE runtime IDs use different plugin slot tables', () => {
  // xEdit can use one sequential list. Slot 02 here is Dragonborn in the editor
  // fixture and HearthFires in the engine.
  const slots = {
    names: ['Skyrim.esm', 'Update.esm', 'Dragonborn.esm', 'Light.esl', 'HearthFires.esm'],
    full: ['Skyrim.esm', 'Update.esm', 'HearthFires.esm', 'Dragonborn.esm'],
    light: ['Light.esl'],
    lightSupported: true,
  };
  assert.deepStrictEqual(runtimeTarget(0x02000801, slots), { plugin: 'HearthFires.esm', localID: 0x801 });
  assert.deepStrictEqual(runtimeTarget(0xfe000801, slots), { plugin: 'Light.esl', localID: 0x801 });
  assert.throws(() => runtimeTarget(0xff000801, slots), /runtime-created/);
  assert.throws(() => runtimeTarget(0x05000801, slots), /unset runtime plugin slot/);
  assert.throws(() => runtimeTarget(0xfe001801, slots), /unset runtime plugin slot/);
  assert.throws(() => runtimeTarget(0xfe000801, { ...slots, lightSupported: false }), /light-plugin support/);
  const vrFull = Array(255);
  vrFull[254] = 'Full.esp';
  assert.deepStrictEqual(runtimeTarget(0xfe12f801, { full: vrFull, lightSupported: false }),
    { plugin: 'Full.esp', localID: 0x12f801 });
});

test('the runtime order decides all three reported VR disagreements', () => {
  const order = [
    'Skyrim.esm', 'Update.esm', 'HearthFires.esm', 'Dragonborn.esm', 'Dawnguard.esm',
    'SkyrimVR.esm', 'ccQDRSSE001-SurvivalMode.esl', 'LegacyoftheDragonborn.esm',
  ];
  const ranks = new Map(order.map((name, i) => [name.toLowerCase(), i]));
  for (const [xelibOverrides, expected] of [
    [['LegacyoftheDragonborn.esm', 'SkyrimVR.esm'], ['SkyrimVR.esm', 'LegacyoftheDragonborn.esm']],
    [['Dawnguard.esm', 'Dragonborn.esm'], ['Dragonborn.esm', 'Dawnguard.esm']],
    [['ccQDRSSE001-SurvivalMode.esl', 'SkyrimVR.esm'], ['SkyrimVR.esm', 'ccQDRSSE001-SurvivalMode.esl']],
  ]) {
    assert.deepStrictEqual(rankChain('Skyrim.esm', xelibOverrides, ranks), ['Skyrim.esm', ...expected]);
  }
  assert.throws(() => rankChain('Skyrim.esm', ['Unknown.esp'], ranks), /unexpected file/);
  assert.throws(() => rankChain('Dawnguard.esm', ['Dragonborn.esm'], ranks), /inconsistent/);
});

test('xEdit must load the complete plugin set before any result', () => {
  verifyLoaded(['Skyrim.esm', 'Patch.esp'], ['Patch.esp', 'skyrim.esm']);
  assert.throws(() => verifyLoaded(['Skyrim.esm', 'Patch.esp'], ['Skyrim.esm']), /different plugin set/);
  assert.throws(() => verifyLoaded(['Skyrim.esm'], ['Skyrim.esm', 'skyrim.esm']), /different plugin set/);
  assert.throws(() => verifyLoaded(['Skyrim.esm'], ['Other.esm']), /different plugin set/);
});

test('with the VR DLC order unknown, only answers that rest on it are refused', () => {
  const uncertain = ['Dawnguard.esm', 'HearthFires.esm', 'Dragonborn.esm'];
  const slots = { uncertain };
  // Two DLCs, and a later plugin wins: the winner is certain, the printed chain order is not.
  assert.deepStrictEqual(unknownOrderIn(['Skyrim.esm', 'Dawnguard.esm', 'Dragonborn.esm', 'USSEP.esp'], slots),
    { winner: false, chain: ['Dawnguard.esm', 'Dragonborn.esm'] });
  // Two DLCs, and one of them wins: both the winner and the chain are unknown.
  assert.deepStrictEqual(unknownOrderIn(['Skyrim.esm', 'dawnguard.esm', 'Dragonborn.esm'], slots),
    { winner: true, chain: ['dawnguard.esm', 'Dragonborn.esm'] });
  // One DLC: nothing about it depends on the DLC order.
  assert.deepStrictEqual(unknownOrderIn(['Skyrim.esm', 'Dawnguard.esm'], slots), { winner: false, chain: [] });
  // Known order: nothing is uncertain.
  assert.deepStrictEqual(unknownOrderIn(['Skyrim.esm', 'Dawnguard.esm', 'Dragonborn.esm'], { uncertain: [] }),
    { winner: false, chain: [] });
});

test('a full FormID in an unknown VR DLC slot is refused, not mapped by a guess', () => {
  const slots = {
    full: ['Skyrim.esm', 'Update.esm', 'Dawnguard.esm', 'HearthFires.esm', 'Dragonborn.esm', 'SkyrimVR.esm', 'A.esp'],
    light: [], lightSupported: false, uncertain: ['Dawnguard.esm', 'HearthFires.esm', 'Dragonborn.esm'],
    dlcProblem: WHY,
  };
  assert.throws(() => runtimeTarget(0x03000801, slots), /load index 03 .*Plugin\.esp:LOCALID/);
  assert.throws(() => runtimeTarget(0x03000801, slots), /no co-save was found.*SKYRIM_RUNTIME_ORDER/);
  assert.deepStrictEqual(runtimeTarget(0x05000801, slots), { plugin: 'SkyrimVR.esm', localID: 0x801 });
  assert.deepStrictEqual(runtimeTarget(0x06000801, slots), { plugin: 'A.esp', localID: 0x801 });
});

test('each command refuses or defers only what rests on the unknown VR DLC order', () => {
  const slots = { uncertain: ['Dawnguard.esm', 'HearthFires.esm', 'Dragonborn.esm'], dlcProblem: WHY };
  const laterWins = ['Skyrim.esm', 'Dawnguard.esm', 'Dragonborn.esm', 'USSEP.esp'];
  const dlcWins = ['Skyrim.esm', 'Dawnguard.esm', 'Dragonborn.esm'];
  const oneDlc = ['Skyrim.esm', 'Dawnguard.esm', 'USSEP.esp'];
  assert.deepStrictEqual(answerFor('winner', laterWins, slots), { winner: 'USSEP.esp' });
  assert.match(answerFor('winner', dlcWins, slots).refuse, /which of Dawnguard.esm, Dragonborn.esm wins/);
  assert.match(answerFor('winner', dlcWins, slots).refuse, /no co-save was found/);
  assert.match(answerFor('chain', laterWins, slots).refuse, /the winner, USSEP.esp, is certain.*no co-save was found/);
  assert.doesNotMatch(answerFor('chain', dlcWins, slots).refuse, /is certain/);
  assert.deepStrictEqual(answerFor('chain', oneDlc, slots), { winner: 'USSEP.esp' });
  assert.deepStrictEqual(answerFor('conflicts', dlcWins, slots), { undecided: true });
  assert.deepStrictEqual(answerFor('conflicts', laterWins, slots), { winner: 'USSEP.esp' });
});

test('an answer names the co-save its VR DLC order was read from', () => {
  const dlcOrder = { order: ['HearthFires.esm', 'Dragonborn.esm', 'Dawnguard.esm'], save: 'Save12.skse', saved: '2026-01-02' };
  assert.strictEqual(dlcOrderLine({ dlcOrder }),
    '# DLC order HearthFires.esm, Dragonborn.esm, Dawnguard.esm as saved in Save12.skse on 2026-01-02');
  assert.strictEqual(dlcOrderLine({ dlcOrder: null }), null);
});
