import { existsSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
const root = resolve(fileURLToPath(new URL('..', import.meta.url)))
for (const file of ['lib/index.js', 'lib/runtime.js', 'lib/contracts.js', 'lib/types/index.d.ts', 'lib/types/runtime.d.ts', 'lib/types/contracts.d.ts']) {
  if (!existsSync(join(root, file))) throw new Error(`missing ${file}`)
}
console.log('Scheduler package structure OK')
