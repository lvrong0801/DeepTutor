import { existsSync } from 'node:fs'
import { readFile } from 'node:fs/promises'
import { join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = resolve(fileURLToPath(new URL('..', import.meta.url)))
for (const file of ['lib/index.js', 'lib/runtime.js', 'lib/contracts.js', 'lib/types/index.d.ts', 'lib/types/runtime.d.ts', 'lib/types/contracts.d.ts']) {
  if (!existsSync(join(root, file))) throw new Error(`missing ${file}`)
}
const manifest = JSON.parse(await readFile(join(root, 'package.json'), 'utf8'))
if (!manifest.peerDependencies['@deepseek-ai/dsh-scope'] || !manifest.files.includes('lib') || manifest.private !== true) {
  throw new Error('invalid infra peer/package boundary')
}
console.log('Infra package structure OK')
