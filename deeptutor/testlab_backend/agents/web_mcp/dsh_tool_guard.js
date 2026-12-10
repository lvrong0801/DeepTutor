/** Testlab 原 ToolLoopGuardMiddleware 的 dsh 原生护栏。
 * 禁用工具不会进入模型目录；每次硬拒绝会留下可恢复的工具错误。
 * 计数按当前 dsh 用户轮次计算，不把只读回读或修复后复跑误判成重复。
 */
// MCP allow/deny lives in dsh_tool_policy.mjs. This guard only accounts for
// execution loops; it never infers a raw MCP dispatch name from a public name.


// The Host's manifest preflight maps this direct import to the actual AgentLoop
// scope module. No physical vendor path or TestCase credentials enter this file.
import { createHash } from 'node:crypto'
// schemastery validates only this plugin's configuration, not model tool data.
// This is an own dependency. Unlike dsh-scope, changing its module identity
// must not change any Agent scope identity.
import z from '@deepseek-ai/schemastery'
import { scopeOf } from '@deepseek-ai/dsh-scope'

export const inject = ['tools']
export const name = 'testlab-tool-guard'
export const Config = z.object({
  sessionId: z.string().default(''),
  maxIdentical: z.number().default(2),
  maxTarget: z.number().default(4),
  // 总量兜底不包含轮询；负数表示仅关闭这一项。
  maxCallsPerTurn: z.number().default(1000),
  // 正常业务操作不按次数惩罚；只在结果证明未推进或失败时才拦截。
  // 有效操作不设同工具次数上限；最多允许八次连续相同结果和四次连续浏览器失败。
  maxNoProgress: z.number().default(8),
  maxConsecutiveFailures: z.number().default(4),
  maxDomainNavigations: z.number().default(12),
  // Server derived from the real BrowserSkill binding. Other agents and
  // isolated legacy guard fixtures retain their existing behavior.
  requireBrowserSkillFirst: z.boolean().default(false),
  // Protected aliases are resolved within BrowserSkill, not a second tool.
})

const targetKeys = {
  run_webtest_suite: ['web_test_id'],
  midscene_web_drive: ['url'],
  execute_scenario: ['scenario_id'],
}
// 只有导航按 URL host 累计；同域的正常点击、填写和求值不是路径试探。
const domainTools = new Set([
  'browser_navigate', 'browser_click', 'browser_type', 'browser_evaluate',
])
const pollingTools = new Set(['get_case_gen_progress', 'get_test_execution_status'])
const emptyTools = new Set(['ls', 'glob'])
const readPrefixes = ['get_', 'list_', 'find_', 'download_', 'read_', 'check_', 'search_']

function rawName(name) {
  if (!name.startsWith('mcp__')) return name
  const parts = name.slice(5).split('__')
  // Playwright tools include their service name twice; other MCP services once.
  return parts.length > 2 && parts[0] === parts[1] ? parts.slice(1).join('__') : parts.at(-1)
}

// Browser failures must not turn into a blanket ban on database queries,
// cleanup, environment checks, or a truthful final response.
function isBrowserTool(name) {
  const raw = rawName(name).toLowerCase()
  return /(^|[._-])browser[._-]/.test(raw) || /^bsk[._-]/.test(raw)
}

function isBrowserSkillTool(name) {
  const parts = name.toLowerCase().split('__')
  return name.toLowerCase().startsWith('mcp__')
    && ['browserskill', 'bsk', 'browser-skill'].includes(parts[1])
    && parts.slice(2).join('__').startsWith('bsk')
}

function isPlaywrightExplorationTool(name) {
  const raw = rawName(name).toLowerCase()
  return name.toLowerCase().startsWith('mcp__playwright__browser_')
    || name.toLowerCase().startsWith('playwright__browser_')
    || raw.startsWith('browser_')
}

 function isUnavailableChannelResult(result) {
  const text = textOf(result).toLowerCase()
  // Never classify page load timeout, login, assertion, CAPTCHA or an empty
  // DOM as a transport failure. Otherwise the alternate channel can hide the
  // exact error the user needs to fix.
  return /daemon|econnrefused|websocket|extension|browser disconnected|browser not connected|no connected browser|browser is not running|session.*(?:create|start).*failed|mcp.*(?:disconnect|closed)|chrome 未按本次工具调用启动|浏览器实例.*不可用|通道.*不可用/.test(text)
}

function canonicalize(value) {
  if (Array.isArray(value)) return value.map(canonicalize)
  if (value !== null && typeof value === 'object') {
    return Object.fromEntries(Object.keys(value).sort().map(key => [key, canonicalize(value[key])]))
  }
  return value
}

function increment(map, key) {
  const value = (map.get(key) ?? 0) + 1
  map.set(key, value)
  return value
}

function textOf(result) {
  return (result.content ?? []).filter(block => block.type === 'text').map(block => block.text).join('\n').trim()
}

function emptyResult(result) {
  if (result.isError) return false
  const text = textOf(result)
  if (['', '[]', '{}', 'null'].includes(text)) return true
  try {
    const value = JSON.parse(text)
    return value === null || value === '' || (Array.isArray(value) && value.length === 0)
      || (value !== null && value.constructor === Object && Object.keys(value).length === 0)
  } catch { return false }
}

export function apply(ctx, config) {
  const states = new WeakMap()

  const toolGuards = new WeakMap()
  const compositions = new Map()

  async function disposeAgent(agent) {
    // Idempotence also covers AgentLoop reversing a failed creation. Once the
    // first disposer exists, callers share it instead of releasing twice.
    const composition = compositions.get(agent)
    if (!composition) {
      states.delete(agent)
      return
    }
    if (composition.disposal) return composition.disposal
    composition.disposed = true
    composition.disposal = (async () => {
      // This signal always resolves, including failed setup. It is deliberately
      // different from composing: rollback must never await its own rejection.
      await composition.settled
      states.delete(agent)
      for (const dispose of composition.effects.splice(0).reverse()) {
        try { dispose() } catch (error) {
          const message = error instanceof Error ? error.message : String(error)
          ctx.logger('testlab-tool-guard').warn(`Web guard cleanup failed: ${message}`)
        }
      }
      if (compositions.get(agent) === composition) compositions.delete(agent)
    })()
    return composition.disposal
  }

  function attachAgent({ agent }) {
    // The config is server-generated. When a trusted Session binding is
    // supplied it is exact; this adapter never infers one from DSH metadata.
    if (config.sessionId && agent.id !== config.sessionId) return
    const previous = compositions.get(agent)
    if (previous) return previous.composing
    let settleComposition
    let resolveComposition
    let rejectComposition
    const settled = new Promise(resolve => { settleComposition = resolve })
    const composing = new Promise((resolve, reject) => {
      resolveComposition = resolve
      rejectComposition = reject
    })
    const composition = {
      effects: [], disposed: false, disposal: undefined, settled, composing,
    }
    // Publish before any asynchronous registration or failure notification.
    compositions.set(agent, composition)
    void (async () => {
      let failure
      try {
        if (composition.disposed) return
        const compose = createAgentFunctions(agent, composition, states, toolGuards, config)
        await compose()
      } catch (error) {
        failure = error
      } finally {
        settleComposition()
      }
      if (failure !== undefined) {
        await disposeAgent(agent)
        rejectComposition(failure)
      } else {
        resolveComposition()
      }
    })().catch(error => {
      settleComposition()
      rejectComposition(error)
    })
    return composing
  }

  ctx.on('agent/created', attachAgent)

  ctx.on('agent/disposed', ({ agent }) => {
    void disposeAgent(agent)
  })
  ctx.effect(() => async () => {
    for (const agent of [...compositions.keys()]) await disposeAgent(agent)
  }, 'testlab-tool-guard.cleanup')
}

function createAgentFunctions(agent, composition, states, toolGuards, config) {
   if (scopeOf(agent.ctx) !== agent) throw new Error('Web guard Agent scope carrier is unavailable')
  return compose

  function stateFor(agent, turn) {
    let state = states.get(agent)
    if (!state || state.turn !== turn) {
      state = {
        turn, calls: 0, counts: new Map(), tools: new Map(), targets: new Map(),
        domains: new Map(), results: new Map(), resultStreaks: new Map(),
        lastRead: new Map(), empty: new Map(), previousEmpty: 0, denied: new WeakSet(),
        failureStreak: 0,
        exploreRoute: 'browser_skill',
        bskSessionStarted: false,
        fallbackNoticePending: false,
      }
      states.set(agent, state)
    }
    return state
  }

  function domain(exec) {
    const url = exec.arguments?.url
    if (typeof url !== 'string' || !url) return undefined
    try { return new URL(url).host.toLowerCase() || 'unknown' } catch { return 'unknown' }
  }

  function recordOutcome(state, raw, result, fingerprint) {
    if (raw === 'bsk_session' && result.isError !== true) state.bskSessionStarted = true
    if ((raw.startsWith('bsk') || isBrowserSkillTool(raw)) && state.exploreRoute === 'browser_skill'
      && result.isError && isUnavailableChannelResult(result)) {
      // One transition per turn. A successful page action never changes the
      // route back and never resets the shared browser failure budget.
      state.exploreRoute = 'playwright_fallback'
      state.fallbackNoticePending = true
    }
    if (result.isError) {
      // A different failing subsystem cannot reset the browser failure chain.
      // Preserve unrelated errors while only a real business success recovers it.
      if (isBrowserTool(raw)) state.failureStreak += 1
      state.resultStreaks.set('consecutive', 0)
      state.results.set('last-nonread', undefined)
      return undefined
    }
    // A real business success breaks the previous browser-only failure chain.
    state.failureStreak = 0
    // 读取是下一步的证据，不把时间戳、焦点或只读回读认作业务推进。
    if (readPrefixes.some(prefix => raw.startsWith(prefix)) || emptyResult(result)) {
      state.resultStreaks.set('consecutive', 0)
      return undefined
    }
    const current = state.results.get('last-nonread')
    const consecutive = current === fingerprint ? state.resultStreaks.get('consecutive') + 1 : 0
    state.resultStreaks.set('consecutive', consecutive)
    return consecutive >= config.maxNoProgress
      ? `系统提示：已连续 ${consecutive} 次操作返回相同结果。报告页面当前状态和阻塞原因，不得换参数继续重复。` : undefined
  }

  // MCP 启停在 mcp-client 中按原始服务名匹配；这里只做通用循环分类与预算控制。
  // 离线 fixture 可使用不带 MCP 协议身份的公开名，不能据此推断线上请求名。
  function denyReason(exec, state, counts) {
    const raw = rawName(exec.name)
    if (config.requireBrowserSkillFirst) {
      if (isBrowserSkillTool(exec.name) && state.exploreRoute !== 'browser_skill') {
        return '系统提示：本轮 BrowserSkill 已确认通道不可用，已切到 Playwright 互补；本轮不要来回切换工种。两路共用失败预算，正式脚本仍为 Python + Playwright。'
      }
      if (isPlaywrightExplorationTool(exec.name) && state.exploreRoute !== 'playwright_fallback') {
        return '系统提示：页面探索和登录必须优先使用 BrowserSkill 的本会话 bsk_*；只有真实通道不可用才允许全程 Playwright 互补。'
      }
    }
    if (pollingTools.has(raw)) return undefined
    if (isBrowserTool(raw) && state.failureStreak >= config.maxConsecutiveFailures) {
      return `系统硬性拦截：已连续收到 ${state.failureStreak} 次浏览器工具失败。停止浏览器操作，报告最后一次错误和已完成的业务步骤；禁止循环重试或擅自修复环境。业务成果管理与如实汇报仍可继续。`
    }
    if ((state.resultStreaks.get('consecutive') ?? 0) >= config.maxNoProgress) {
      return `系统硬性拦截：已连续 ${state.resultStreaks.get('consecutive')} 次工具调用返回相同结果，页面或任务没有可证明的进展。先报告当前页面、已完成的业务步骤与阻塞原因，不得换参数继续重复。`
    }
    if (config.maxCallsPerTurn >= 0 && state.calls > config.maxCallsPerTurn) {
      return `系统硬性停止：本轮工具调用已达总量兜底上限 ${config.maxCallsPerTurn} 次。停止探测，基于已有结果收束并如实说明卡点。`
    }
    if (counts.target > config.maxTarget) {
      return `系统硬性拦截：${raw} 对同一执行目标本轮已执行 ${counts.target} 次（上限 ${config.maxTarget}，包含修复复跑）。装饰参数不会创建新目标，必须转人工介入。`
    }
    if (counts.domain > config.maxDomainNavigations) {
      return `系统硬性拦截：${exec.name} 对同一域的导航已达 ${counts.domain} 次（上限 ${config.maxDomainNavigations}）。停止 cache-buster/路径试探并报告已访问位置；同域内的填写、点击与表单操作不受导航预算限制。`
    }
    if ((counts.empty || state.empty.get(raw) || 0) >= 3) {
      return `系统硬性拦截：${exec.name} 已连续 ${counts.empty || state.empty.get(raw)} 次返回空结果。目标不在已查路径，停止换 pattern，向用户确认实际位置。`
    }
    const read = readPrefixes.some(prefix => raw.startsWith(prefix))
    if (counts.identical >= config.maxIdentical && !read && targetKeys[raw] === undefined) {
      return `系统拦截：${exec.name} 以完全相同参数调用 ${counts.identical} 次。先逐字分析上次结果；不得原样重发，改用其他工具或如实请求用户协助。`
    }
    return undefined
  }

  function attachNotice(guard, raw) {
    const state = guard.state
    if (emptyTools.has(raw)) {
      const count = state.empty.get(raw) ?? 0
      return count >= 2 ? `工具 ${raw} 已连续 ${count} 次空探查。停止换 pattern，确认实际路径。` : undefined
    }
    const resultKey = `${raw}|${guard.previousFingerprints.get('last-nonread')}`
    const count = guard.previousStreaks.get(resultKey) ?? 0
    return count >= 4 && count % 4 === 0
      ? `工具 ${raw} 已连续 ${count} 次返回相同结果。换语法不会有新信息，改换工具或报告阻塞。` : undefined
  }

  function compose() {
    // Tool allow/deny belongs exclusively to dsh_tool_policy.mjs. Keep the
    // registration and guard disposal below under this Agent's lifetime.
    const effects = composition.effects
    const register = effect => {
      if (composition.disposed) throw new Error('Web guard Agent composition was disposed during setup')
      const dispose = effect()
      effects.push(dispose)
      if (composition.disposed) throw new Error('Web guard Agent composition was disposed during setup')
      return true
    }

    register(() => agent.ctx.on('tools/pre-execute', function (exec, next) {
      if (exec.agent !== agent || exec.parent !== undefined) return next()
      const state = stateFor(exec.agent, exec.agent.ctx.agents.turnBoundaryOf(exec.agent.session).lastTurn)
      const raw = rawName(exec.name)
      const polling = pollingTools.has(raw)
      const key = JSON.stringify([raw, canonicalize(exec.arguments)])
      const target = targetKeys[raw]?.map(field => String(exec.arguments?.[field] ?? '<missing>')).join('|')
      const host = domainTools.has(raw) ? domain(exec) : undefined
      const counts = polling ? {} : {
        identical: increment(state.counts, key),
        tool: increment(state.tools, raw),
        target: target === undefined ? 0 : increment(state.targets, `${raw}|${target}`),
        domain: raw === 'browser_navigate' && host !== undefined ? increment(state.domains, host) : 0,
        empty: 0,
      }
      if (!polling) state.calls += 1
      toolGuards.set(exec, {
        state, counts, raw, key, previousEmpty: state.previousEmpty,
        previousFingerprints: new Map(state.results),
        previousStreaks: new Map(state.resultStreaks),
      })
      return next()
    }, { global: true }))

    // Keep visibility in the actual Agent layer. The root tools service is
    // receiver-bound and would make tools.guard() a context-global rule.
    register(() => agent.ctx.tools.guard(exec => {
      if (exec.agent !== agent || exec.parent !== undefined) return undefined
      const state = states.get(agent)
      if (!state) return undefined
      const guard = toolGuards.get(exec)
      // Business cleanup remains available after browser failures; the guard
      // does not reuse that successful call's non-browser failure chain.
      if (!guard) return undefined
      // Only an actual non-browser success may reset this failure chain in
      // recordOutcome, never an attempted business call before its result.
      const reason = denyReason(exec, state, guard.counts)
      if (reason !== undefined) state.denied.add(exec)
      return reason
    }))

    register(() => agent.ctx.on('tools/post-execute', async function (exec, _result, next) {
      if (exec.agent !== agent) return next()
      const guard = toolGuards.get(exec)
      if (guard?.state.denied.has(exec)) {
        toolGuards.delete(exec)
        return next()
      }
      const downstream = await next()
      if (!guard) return downstream
      toolGuards.delete(exec)
      if (downstream.kind !== 'accept') return downstream
      const { state, raw, key, previousFingerprints, previousStreaks } = guard
      const result = {
        content: _result.content ?? downstream.content,
        isError: _result.isError === true || downstream.kind === 'block',
      }
      let outcomeNotice
      // 只统计实际返回的读取、空结果和重复结果。
      const read = readPrefixes.some(prefix => raw.startsWith(prefix))
      let unchangedRead = false
      if (!pollingTools.has(raw)) {
        const text = result.isError ? `error|${textOf(result)}` : textOf(result)
        const fp = createHash('sha256').update(text.slice(0, 200)).digest('hex')
        outcomeNotice = recordOutcome(state, raw, result, fp)
        if (emptyTools.has(raw)) {
          const count = emptyResult(result) ? guard.previousEmpty + 1 : 0
          state.empty.set(raw, count)
          state.previousEmpty = count
          guard.counts.empty = count
        } else if (read) {
          unchangedRead = !result.isError && state.lastRead.get(key) === fp
          previousFingerprints.set(key, fp)
          state.lastRead.set(key, fp)
        } else {
          const last = guard.previousFingerprints.get('last-nonread')
          const resultKey = `${raw}|${fp}`
          const count = last === fp ? (guard.previousStreaks.get(resultKey) ?? 0) + 1 : 1
          guard.previousStreaks.set(resultKey, count)
          guard.previousFingerprints.set('last-nonread', fp)
          state.resultStreaks.set(resultKey, count)
          state.results.set('last-nonread', fp)
        }
      }
      const routeNotice = state.fallbackNoticePending
        ? 'BrowserSkill 通道不可用：本轮已切换 Playwright 互补，共用失败预算，不再来回切换；正式脚本仍为 Python + Playwright。' : undefined
      state.fallbackNoticePending = false
      const reason = routeNotice ?? (isBrowserTool(raw) && state.failureStreak >= config.maxConsecutiveFailures
        ? `系统提示：已收到 ${state.failureStreak} 次连续浏览器工具失败。必须停止浏览器重试，报告最后一次错误和已完成的业务步骤；禁止擅自修复环境。业务成果管理与如实汇报仍可继续。`
        : (outcomeNotice ?? (unchangedRead
          ? '本次读取与上次相同参数的结果一致，无需再次回读确认。' : attachNotice(guard, raw))))
      if (!reason) return downstream
      if (result.isError) {
        // An already failed tool must remain an error. The middleware decision
        // itself is not the raw tool result, so use corrective feedback instead
        // of treating a bare accept as if it contained that result's content.
        return {
          kind: 'block',
          feedback: [...(_result.content ?? downstream.content ?? []), { type: 'text', text: `浏览器提示：${reason}` }],
          ...(downstream.additionalContexts ? { additionalContexts: downstream.additionalContexts } : {}),
        }
      }
      return {
        ...downstream,
        content: [...(_result.content ?? downstream.content ?? []), { type: 'text', text: reason }],
      }
    }, { global: true }))
  }
}

export default { name, inject, Config, apply }
