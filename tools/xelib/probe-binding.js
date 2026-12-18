// Exercise module loading only. Do not initialize xEdit or load a plugin.
const { createRequire } = require('node:module');
const path = require('node:path');

const fromToolkit = createRequire(path.join(path.resolve(process.argv[2]), 'package.json'));
fromToolkit('koffi');
fromToolkit('xeditlib');
process.stdout.write('XEditLib / koffi ready\n');
