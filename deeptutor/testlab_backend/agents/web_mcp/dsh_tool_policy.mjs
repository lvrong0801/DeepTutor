/**
 * DSH rc.3 compatibility: the published lib may omit MCP tool filter support
 * present in src. Apply trusted raw-name policy in the public ToolRuntime.
 * Public Agent-scoped restrict() intersects with any future native `when`;
 * a native false cannot be reopened. This never changes MCP wire names,
 * definition objects, registration conditions or dispatch functions.
 */
import { readFileSync } from 'node:fs'
import { createHash } from 'node:crypto'
import z from '@deepseek-ai/schemastery'
import { scopeOf } from '@deepseek-ai/dsh-scope'

export const name = 'testlab-mcp-tool-policy'
export const inject = ['tools']
export const Config = z.object({ policyFile: z.string().required() })
export const composePolicyName = 'testlab-mcp-tool-policy'
const MAX_PUBLIC_NAME_LENGTH = 64
const INVALID_NAME_CHARS = /[^A-Za-z0-9_-]/g

function publicToolName(serverName, rawName) {
  const joined = `mcp__${serverName}__${rawName}`
  const normalized = joined.replace(INVALID_NAME_CHARS, '_')
  if (normalized === joined && normalized.length <= MAX_PUBLIC_NAME_LENGTH) return normalized
  const hash = createHash('sha256').update(`${serverName}\0${rawName}`)
    .digest('hex').slice(0, 12)
  return `${normalized.slice(0, MAX_PUBLIC_NAME_LENGTH - 13)}_${hash}`
}

function compiledPolicies(input) {
  if (!Array.isArray(input)) throw new Error('Testlab MCP policy must be an array')
  const policies = new Map()
  for (const server of input) {
    if (!server || !/^[A-Za-z0-9_-]{1,32}$/.test(server.serverName)
      || policies.has(server.serverName)) {
      throw new Error('Testlab MCP policy has an invalid or duplicate serverName')
    }
    const result = {}
    for (const field of ['enabledTools', 'disabledTools']) {
      if (!Array.isArray(server[field])
        || server[field].some(name => typeof name !== 'string' || !name)) {
        throw new Error(`Testlab MCP ${field} must contain non-empty names`)
      }
      result[field] = new Set(server[field].flatMap(name => [
        name, publicToolName(server.serverName, name),
      ]))
    }
    policies.set(`mcp__${server.serverName}__`, result)
  }
  return policies
}

export function apply(ctx, config) {
  const policies = compiledPolicies(JSON.parse(readFileSync(config.policyFile, 'utf8')))
  const agents = new Map()
  // Both presentation and this execution guard consult the same immutable
  // configuration. A stale tool-set or direct MCP invocation cannot bypass it.
  ctx.tools.guard((exec) => {
    const state = agents.get(exec.agent)
    if (state === undefined || state.disposed) return undefined
    const policy = [...policies].find(([prefix]) => exec.name.startsWith(prefix))?.[1]
    if (policy === undefined) return undefined
    // Scoped registrations are explicitly exempt from restrict(). Check the
    // definition actually visible to this Agent at execution time, rather than
    // relying solely on a registration-change notification having refreshed.
    const global = ctx.tools.get(exec.name)
    const local = ctx.tools.definitions(exec.agent).find(tool => tool.name === exec.name)
    if (local !== undefined && local !== global) {
      return `Testlab MCP tool has an unfilterable Agent-local shadow: ${exec.name}`
    }
    if (policy.disabledTools.has(exec.name)
      || (policy.enabledTools.size !== 0 && !policy.enabledTools.has('*')
        && !policy.enabledTools.has(exec.name))) {
      return 'UNKNOWN_TOOL'
    }
    return undefined
  })
  let scheduled = false

  // restrict() and its disposer emit the same tools/change signal as a real
  // registration mutation. Refresh after the current synchronous batch rather
  // than recursively rebinding scoped Services while that signal is emitted.
  function refreshAgents() {
    if (scheduled) return
    scheduled = true
    queueMicrotask(() => {
      scheduled = false
      for (const state of [...agents.values()]) {
        if (state.disposed || state.failure !== undefined) continue
        try {
          refresh(state)
        } catch (error) {
          // Preserve a previously working restriction, but never present a
          // failed refresh as ready. Guard rejects before probe/dispatch-start.
          state.failure = error
          state.failureGuard = state.agent.ctx.tools.guard(() => String(error))
        }
      }
    })
  }

  function refresh(state) {
    const { agent } = state
    if (state.disposed) return
    if (scopeOf(agent.ctx) !== agent) throw new Error('Testlab MCP Agent scope carrier is unavailable')
    if (scopeOf(agent.ctx.tools.ctx) !== agent) {
      throw new Error('Testlab MCP Agent tools service is not bound to its Agent scope')
    }
    const definitions = ctx.tools.definitions()
    const globalTools = new Map(definitions.map(tool => [tool.name, tool]))
    for (const tool of ctx.tools.definitions(agent)) {
      const policy = [...policies].find(([prefix]) => tool.name.startsWith(prefix))
      if (policy !== undefined && globalTools.get(tool.name) !== tool) {
        throw new Error(`Testlab MCP tool has an unfilterable Agent-local shadow: ${tool.name}`)
      }
    }
    const denied = []
    for (const tool of definitions) {
      const policy = [...policies].find(([prefix]) => tool.name.startsWith(prefix))?.[1]
      if (policy === undefined) continue
      if (policy.disabledTools.has(tool.name)
        || (policy.enabledTools.size !== 0 && !policy.enabledTools.has('*')
          && !policy.enabledTools.has(tool.name))) denied.push(tool.name)
    }
    // An empty allow is forbidden by rc.3. Deny-only is the complete mask when
    // there are no other global tools to name; adding a tool refreshes it to an
    // explicit allow+deny mask before the old restriction is released.
    const allow = definitions.map(tool => tool.name).filter(name => name !== 'run_code')
    const key = JSON.stringify({ allow, denied })
     if (state.key === key) return
    const release = allow.length > 0
      ? agent.ctx.tools.restrict({ allow, deny: denied })
      : agent.ctx.tools.restrict({ deny: denied })
    const previous = state.release
    state.release = release
    state.key = key
    if (previous !== undefined) previous()
  }

  function disposeAgent(state) {
    if (state.disposal !== undefined) return state.disposal
    const release = state.release
    const failureGuard = state.failureGuard
    state.disposed = true
    state.release = undefined
    state.failureGuard = undefined
    state.key = undefined
    if (agents.get(state.agent) === state) agents.delete(state.agent)
    state.disposal = (async () => {
      if (failureGuard !== undefined) await failureGuard()
      if (release !== undefined) await release()
    })()
    return state.disposal
  }

  ctx.on('agent/created', ({ agent }) => {
    if (agents.has(agent)) throw new Error('Testlab MCP Agent policy is already composed')
    const state = {
      agent, key: undefined, release: undefined, disposal: undefined,
      failure: undefined, failureGuard: undefined, disposed: false,
    }
    agents.set(agent, state)
    try { refreshAgents() } catch (error) {
      void disposeAgent(state)
      throw error
    }
  }, { global: true })
  ctx.on('tools/change', refreshAgents, { global: true })
  ctx.on('agent/disposed', ({ agent }) => {
    const state = agents.get(agent)
    if (state !== undefined) return disposeAgent(state)
  }, { global: true })
  ctx.effect(() => async () => {
    for (const state of [...agents.values()]) await disposeAgent(state)
  }, 'testlab-mcp-tool-policy.cleanup')
}

export default { name, inject, apply }
