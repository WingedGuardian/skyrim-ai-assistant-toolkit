// Exercise module loading only. Do not initialize xEdit or load a plugin.
const { createRequire } = require('node:module');
const fs = require('node:fs');
const path = require('node:path');

const root = path.resolve(process.argv[2]);
const fromToolkit = createRequire(path.join(root, 'tools', 'skyrim-winner.js'));
const local = path.join(root, 'tools', 'xelib', 'xelib.js');
try {
    fromToolkit('xeditlib');
} catch (error) {
    if (!fs.existsSync(local)) throw error;
    fromToolkit(local);
}
process.stdout.write('XEditLib / koffi ready\n');
