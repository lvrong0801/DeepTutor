import { readFileSync } from 'node:fs'

const manifest = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'))
if (manifest.name !== '@testlab/dsh-domain-android' || manifest.engines?.dsh !== '0.2.1-rc.3') {
  throw new Error('Unexpected package or DSH baseline')
}
for (const path of ['lib/index.js', 'lib/contracts.js', 'lib/runtime.js', 'lib/script.js', 'lib/scenario.js', 'lib/types/index.d.ts', 'lib/types/scenario.d.ts']) {
  readFileSync(new URL('../' + path, import.meta.url))
}
console.log('Android package structure OK')
