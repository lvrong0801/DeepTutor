import { readFileSync } from 'node:fs'
import type { Context } from '@deepseek-ai/cordis'
import type { PreToolDecision, ToolExecution } from '@deepseek-ai/dsh-tools'
import z from '@deepseek-ai/schemastery'
import { parseSchedulerBinding } from './contracts.ts'
import { authorizeTaskArguments, registerSchedulerProjection, TASK_TOOL_NAME } from './runtime.ts'

export const name = 'testlab-domain-scheduler'
export const inject = ['tools', 'sessionProjections']
export const Config = z.object({ configFile: z.string().required() })

export async function apply(ctx: Context, config: { configFile: string }) {
  const binding = parseSchedulerBinding(JSON.parse(readFileSync(config.configFile, 'utf8')))
  let dispose: (() => Promise<void>) | undefined
  const guards = new Map<import('@deepseek-ai/dsh-agent').Agent, () => void>()
  try {
    dispose = await registerSchedulerProjection(ctx, binding)
    ctx.on('agent/created', ({ agent }) => {
      if (agent.session.id !== binding.sessionId || guards.has(agent)) return
      guards.set(agent, agent.ctx.on('tools/pre-execute', async (exec: ToolExecution, next: () => Promise<PreToolDecision>) => {
        if (exec.agent?.session.id !== binding.sessionId || exec.name !== TASK_TOOL_NAME) return next()
        if (authorizeTaskArguments(binding, exec.arguments)) return next()
        return { kind: 'deny', reason: 'Only the bound project and ScheduledTask can be triggered' }
      }))
      return undefined
    })
    ctx.on('agent/disposed', ({ agent }) => { guards.get(agent)?.(); guards.delete(agent) })
    ctx.effect(() => async () => {
      for (const disposeGuard of guards.values()) disposeGuard()
      guards.clear()
      if (dispose !== undefined) await dispose()
    }, 'testlab-domain-scheduler.close')
  } catch (error) {
    if (dispose !== undefined) await dispose()
    throw error
  }
}

export default { name, inject, Config, apply }
export * from './contracts.ts'
export { authorizeTaskArguments, metadataFromTaskTrigger, registerSchedulerProjection } from './runtime.ts'
