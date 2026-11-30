import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'

const manifest = JSON.parse(await readFile(new URL('../package.json', import.meta.url), 'utf8')) as {
  main: string
  types: string
  exports: Record<string, unknown>
}
assert.equal(manifest.main, './lib/index.js')
assert.equal(manifest.types, './lib/types/index.d.ts')
for (const [subpath, target] of Object.entries(manifest.exports)) {
  if (typeof target === 'string') assert.ok(fileURLToPath(new URL(`../${target.slice(2)}`, import.meta.url)))
  else {
    assert.ok(typeof target === 'object' && target !== null, subpath)
    for (const file of Object.values(target as Record<string, string>)) {
      const url = new URL(`../${file.slice(2)}`, import.meta.url)
      const content = await readFile(url, 'utf8')
      assert.ok(content.length > 0, file)
    }
  }
}
await import(new URL('../lib/index.js', import.meta.url).href)
console.log('Compiled package entrypoints and type declarations resolve.')
