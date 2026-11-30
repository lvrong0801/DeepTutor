import { readFileSync } from 'node:fs'
import type { Context } from '@deepseek-ai/cordis'
import { defineTool } from '@deepseek-ai/dsh-tools'
import z from '@deepseek-ai/schemastery'
import { PerfExecutionRuntime, registerPerfProjection } from './runtime.ts'
import { parsePerfBinding, perfPlanMetadataSchema } from './contracts.ts'

export const name = 'testlab-domain-perf'
export const inject = ['tools', 'sessionProjections']
export const Config = z.object({ configFile: z.string().required() })

export async function apply(ctx: Context, config: { configFile: string }) {
  const runtime = new PerfExecutionRuntime(parsePerfBinding(JSON.parse(readFileSync(config.configFile, 'utf8'))))
  let disposeProjection: (() => Promise<void>) | undefined
  try {
    disposeProjection = await registerPerfProjection(ctx, runtime)
    const disposers = new Map<import('@deepseek-ai/dsh-agent').Agent, () => void>()
    ctx.on('agent/created', ({ agent }) => {
      if (agent.session.id !== runtime.binding.sessionId || disposers.has(agent)) return
      disposers.set(agent, agent.ctx.tools.register(defineTool({
        name: 'testlab_perf_plan_create',
        description: 'Create a bounded performance test plan using exact model ID, authorized concurrency and key-shard guard. Never performs production requests or reads credentials.',
        parameters: {
          root: { type: 'string', description: 'Optional output root already fixed in the Host binding; model input cannot change it.' },
        },
        output: {
          schema: { type: 'object', additionalProperties: true },
          render: (_args, value) => [{ type: 'text' as const, text: JSON.stringify(value) }],
          presentationMeta: (_args, value) => perfPlanMetadataSchema.parse(value),
        },
        execute: (args, exec) => runtime.create(runtime.binding, args, exec),
        presentCall: () => ({ card: 'generic', title: 'Create bounded performance plan', kind: 'read' }),
      })))
    })
    ctx.on('agent/disposed', ({ agent }) => {
      disposers.get(agent)?.()
      disposers.delete(agent)
    })
    ctx.effect(() => async () => {
      for (const dispose of disposers.values()) dispose()
      disposers.clear()
      if (disposeProjection !== undefined) await disposeProjection()
      await runtime.close()
    }, 'testlab-domain-perf.close')
  } catch (error) {
    void runtime.close().catch(closeError => ctx.logger('testlab-domain-perf').warn(`Rollback failed: ${String(closeError)}`))
    if (disposeProjection !== undefined) await disposeProjection()
    throw error
  }
}

export default { name, inject, Config, apply }
export { PerfExecutionRuntime, guardedCap, guardedTiers } from './runtime.ts'
export * from './contracts.ts'
