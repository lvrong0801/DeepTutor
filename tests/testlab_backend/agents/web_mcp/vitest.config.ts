import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { readFileSync } from 'node:fs'
import { defineConfig } from '../../../../vendor/deepseek-harness/node_modules/vitest/dist/config.js'
import { standardDecoratorPlugin, vitestExecArgv } from '../../../../vendor/deepseek-harness/vitest.shared.ts'

const dshRoot = dirname(fileURLToPath(new URL('../../../../vendor/deepseek-harness/tsconfig.base.json', import.meta.url)))
const tsconfig = JSON.parse(readFileSync(resolve(dshRoot, 'tsconfig.base.json'), 'utf8').replace(/^\s*\/\/.*$/gm, ''))
// This test belongs to DeepTutor rather than the dsh root. Translate the same
// source aliases explicitly because vite-tsconfig-paths ignores outside importers.
const alias = Object.entries(tsconfig.compilerOptions.paths).map(([find, targets]) => ({
  find: targets[0].endsWith('/*') ? new RegExp(`^${find.replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace('\\*', '(.*)')}$`) : find,
  replacement: resolve(dshRoot, targets[0].replace(/\/\*$/, '')),
}))

export default defineConfig({
  root: dshRoot,
  plugins: [standardDecoratorPlugin()],
  resolve: { alias },
  test: {
    include: ['../../tests/testlab_backend/agents/web_mcp/dsh_tool_guard.spec.ts'],
    pool: 'forks',
    execArgv: vitestExecArgv,
    testTimeout: 30_000,
  },
})
