// DSH-version-sensitive Session creation adapter. Never submit a model task.
import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { pathToFileURL } from 'node:url'
import { createRequire } from 'node:module'
import { dirname, join } from 'node:path'

const {
  dshHome, patch, cliBin, mode = 'create', resumeSessionId,
} = JSON.parse(process.argv[2] || '{}')
if (!['create', 'resume'].includes(mode)) {
  throw new Error('Session adapter only supports create and resume inspection')
}
if (mode === 'resume' && (typeof resumeSessionId !== 'string'
    || !/^session-[0-9a-fA-F-]{36}$/.test(resumeSessionId))) {
  throw new Error('resume inspection requires an exact valid Session ID')
}
if (typeof dshHome !== 'string' || !dshHome || typeof patch !== 'string' || !patch
    || typeof cliBin !== 'string' || !cliBin) {
  throw new Error('create Session requires isolated dshHome, patch and CLI paths')
}
const configured = JSON.parse(process.argv[2] || '{}')
const allowedKeys = new Set(['dshHome', 'patch', 'cliBin', 'mode', 'resumeSessionId', 'newSessionId', 'inspectDomain'])
if (Object.keys(configured).some(key => !allowedKeys.has(key))) {
  throw new Error('Session adapter rejects undeclared configuration')
}
for (const [key, value] of Object.entries({
  newSessionId: configured.newSessionId, inspectDomain: configured.inspectDomain,
})) {
  if (value !== undefined && (typeof value !== 'string' || !/^[A-Za-z0-9-]{1,128}$/.test(value))) {
    throw new Error(`${key} must be a bounded identifier`)
  }
}
if (mode === 'resume' && (configured.newSessionId !== undefined || configured.inspectDomain !== undefined)) {
  throw new Error('resume inspection cannot select a new identity or domain')
}
if (mode === 'create' && configured.newSessionId !== undefined
    && !/^session-[0-9a-fA-F-]{36}$/.test(configured.newSessionId)) {
  throw new Error('create Session requires an exact valid new Session ID')
}
if (configured.inspectDomain !== undefined) {
  if (configured.inspectDomain !== 'testcase' || configured.newSessionId === undefined) {
    throw new Error('domain inspection requires the authorized new Session')
  }
  const values = [
    process.env.TESTLAB_DSH_TESTCASE_PROVIDER_TOKEN,
    process.env.TESTLAB_DSH_TESTCASE_BRIDGE_TOKEN,
  ]
  if (values.some(value => typeof value !== 'string' || value.length < 16 || value.length > 4096)) {
    throw new Error('authorized create-only binding is absent')
  }
}
// Resolve public exports through this CLI's declared dependency links. The
// package specifiers remain stable; only the installation layout is adapted.
const cliRequire = createRequire(pathToFileURL(cliBin))
const load = async name => {
  if (name.startsWith('@deepseek-ai/dsh/') || name === '@deepseek-ai/dsh-session/types') {
    return import(pathToFileURL(cliRequire.resolve(name)).href)
  }
  const manifest = cliRequire.resolve('@deepseek-ai/dsh-app-boot/package.json')
  const dependencyRequire = createRequire(join(dirname(manifest), 'noop.cjs'))
  return import(pathToFileURL(dependencyRequire.resolve(name)).href)
}
const { runProfile } = await load('@deepseek-ai/dsh/profile-boot')
const { loadLayeredEnv } = await load('@deepseek-ai/dsh-app-boot')
const { SessionId } = await load('@deepseek-ai/dsh-session/types')
const { renderPrompt } = await load('@deepseek-ai/dsh-system-prompt')

const DOMAIN_TOOL_NAMES = ['testcase_case_lookup', 'testcase_case_create', 'testcase_case_update']

async function inspectTestcase(ctx, agent) {
  // Public inspection APIs only. No tools.execute(), followup() or steer().
  assert.equal(agent.session.seq, 0, 'create-only Session must not have model events')
  const assembly = await ctx.systemPrompt.assemble({ scope: agent })
  const prompt = renderPrompt(assembly)
  if (!prompt.includes('test-case design specialist')) {
    throw new Error('testcase persona is absent from the bound Agent scope')
  }
  const skills = (await ctx.skills.list({ scope: agent }))
    .filter(skill => skill.name === 'testcase-design')
  if (skills.length !== 1 || skills[0].provider !== 'testlab-domain-testcase') {
    throw new Error('testcase-design skill lacks one winning plugin source')
  }
  const domainTools = [...new Set(ctx.tools.definitions(agent)
    .map(tool => tool.name).filter(name => name.startsWith('testcase_case_')))]
  assert.deepEqual(domainTools.sort(), [...DOMAIN_TOOL_NAMES].sort())
  for (const name of ['get_test_case_detail_tool', 'create_test_case_tool', 'update_test_case_tool']) {
    if (ctx.tools.definitions(agent).some(tool => tool.name === name || tool.name.endsWith('__' + name))) {
      throw new Error('an old single-TestCase CRUD tool remains visible: ' + name)
    }
  }
  const projection = ctx.sessionProjections.stateOf(agent.session, 'testcase')
  assert.deepEqual(projection, {
    schema: 'testcase/chat-turn.v1', records: [], latestSaved: null,
    counts: { reads: 0, saves: 0 },
  })
  return {
    tools: domainTools.sort(),
    skillProvider: skills[0].provider,
    hasPersona: true,
    projection,
  }
}

async function main() {
  let running
  let sessionId
  let domainEvidence
  try {
    for (const key of Object.keys(process.env)) {
      if (key.toUpperCase().includes('PROXY')) delete process.env[key]
    }
    process.env.DSH_HOME = dshHome
    running = await runProfile({
      environment: loadLayeredEnv('dsh'), profile: 'headless',
      patchFiles: [patch], args: [],
    })
    const ctx = running.ctx
    const agents = ctx.get('agents')
    const sessions = ctx.get('sessions')
    const model = ctx.get('agentDefaultModel')
    if (!agents || !sessions || !model) throw new Error('DSH Session services are not ready')
    if (ctx.get('headlessStartup')?.task !== undefined || ctx.get('cmdlineArgs')?.get().length) {
      throw new Error('create-only profile unexpectedly received a model task')
    }
    // fs.processPath() is the same cwd normalization used by headless runner.
    const fs = ctx.get('fs')
    const cwd = fs ? fs.processPath(await fs.resolve('.')) : process.cwd()
    const requestedSessionId = configured.newSessionId
    let compositionSettled = false
    const beforePublish = async (_agentCtx, agent) => {
      if (agent.session.id !== sessionId || agent.session.header.cwd !== cwd) {
        throw new Error('unpublished DSH Agent identity differs from the authorized Session')
      }
      if (agent.session.seq !== before.length) {
        throw new Error('unpublished DSH Agent received an unexpected model event')
      }
      return { commit: () => { compositionSettled = true } }
    }
    let before = []
    if (mode === 'resume') {
      const existing = await ctx.sessionQuery.observeSession(SessionId(resumeSessionId))
      try {
        if (String(existing.header.id) !== resumeSessionId || existing.header.cwd !== cwd) {
          throw new Error('persisted Session identity or cwd differs from the requested resume')
        }
        before = existing.events
      } finally {
        existing[Symbol.dispose]()
      }
    }
    sessionId = mode === 'resume'
      ? SessionId(resumeSessionId)
      : SessionId(requestedSessionId ?? `session-${randomUUID()}`)
    const handle = mode === 'resume'
      ? await agents.resume({
        resumeSessionId: sessionId,
        agentOptions: { ...model.currentSelection() }, setup: beforePublish,
      })
      : await agents.create({
        sessionId, meta: { cwd }, agentOptions: { ...model.currentSelection() },
        setup: beforePublish,
      })
    if (!compositionSettled) throw new Error('DSH did not commit its public Agent setup')
    try {
      const resumed = handle.agent.session.snapshotEvents()
      const added = resumed.slice(before.length)
      const prefixUnchanged = before.length === 0 || before.every((event, index) => (
        JSON.stringify(resumed[index]) === JSON.stringify(event)
      ))
      // DSH's official resume appends a session/end-seed marker to delimit the
      // adopted prefix. It is not a model message, a tool call or a testcase
      // domain record; preserving the prefix does not make Bridge ACKs replayed.
      if (handle.agent.session.id !== sessionId || handle.agent.session.header.cwd !== cwd
          || !prefixUnchanged || added.some(event => event.type !== 'session/end-seed')) {
        throw new Error('DSH resumed an unexpected Session or event history')
      }
      if (configured.inspectDomain === 'testcase') {
        domainEvidence = await inspectTestcase(ctx, handle.agent)
      }
      if (mode === 'create' && before.length === 0 && added.length !== 0) {
        throw new Error('DSH created an unexpected event history')
      }
      if (await sessions.flush(handle.agent.session) === false) {
        throw new Error('DSH failed to flush the Session header')
      }
    } finally {
      await handle.dispose()
    }
    const observation = await ctx.sessionQuery.observeSession(sessionId)
    try {
      if (observation.header.id !== sessionId || observation.header.cwd !== cwd
          || observation.events.length !== before.length
          || (mode === 'resume' && !before.every((event, index) => (
            JSON.stringify(observation.events[index]) === JSON.stringify(event)
          )))) {
        throw new Error('DSH created an unexpected Session or event history')
      }
    } finally {
      observation[Symbol.dispose]()
    }
    const result = JSON.stringify({
      sessionId: String(sessionId), cwd,
      ...(domainEvidence === undefined ? {} : { domainEvidence }),
    })
    // Release the writer and every root plugin before publishing the identity.
    await running.shutdown.shutdown(0)
    running = undefined
    process.stdout.write(result + '\n')
  } catch (error) {
    if (running) await running.shutdown.shutdown(1).catch(() => {})
    throw error
  }
}

await main()
