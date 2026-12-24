import { cpSync, copyFileSync, mkdirSync } from 'node:fs';

const output = 'dist/SHIEP-Extension';
mkdirSync(output, { recursive: true });
cpSync('extension', output, { recursive: true });
copyFileSync('node_modules/json5/dist/index.min.js', output + '/json5.min.js');
copyFileSync('node_modules/json5/LICENSE.md', output + '/JSON5-LICENSE.md');
copyFileSync('../LICENSE', output + '/LICENSE');
