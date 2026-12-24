import { copyFileSync, mkdirSync, readdirSync } from 'node:fs';

const output = 'dist/SHIEP-Extension';
mkdirSync(output, { recursive: true });
for (const file of readdirSync('extension')) {
  copyFileSync('extension/' + file, output + '/' + file);
}
copyFileSync('node_modules/json5/dist/index.min.js', output + '/json5.min.js');
copyFileSync('node_modules/json5/LICENSE.md', output + '/JSON5-LICENSE.md');
copyFileSync('../LICENSE', output + '/LICENSE');
