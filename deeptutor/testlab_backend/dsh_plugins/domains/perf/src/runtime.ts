import { mkdir, writeFile } from 'node:fs/promises'
import { dirname, join } from 'node:path'
import { createHash } from 'node:crypto'
import type { Context } from '@deepseek-ai/cordis'
import type { SessionEvent } from '@deepseek-ai/dsh-session'
import type { ToolRunContext } from '@deepseek-ai/dsh-tools'
import {
  MODELS, PROJECTION_KEY, type PerfBinding, type PerfPlanMetadata, type PerfProjectionState,
  PerfDomainError, parsePerfBinding, perfPlanMetadataSchema,
} from './contracts.ts'

function digest(value: unknown): string {
  return createHash('sha256').update(JSON.stringify(value) ?? 'undefined').digest('hex')
}

export function guardedCap(binding: PerfBinding): number {
  const model = MODELS[binding.modelId]
  return Math.min(model.totalLimit, model.perKeyLimit * binding.keyCount)
}

export function guardedTiers(binding: PerfBinding): PerfPlanMetadata['tiers'] {
  const model = MODELS[binding.modelId]
  const cap = guardedCap(binding)
  let values = [...new Set(binding.tiers.map(value => Math.min(value, cap)))].sort((a, b) => a - b)
  if (binding.purpose === 'choke') values = [0.3, 0.7, 0.9].map(ratio => Math.max(1, Math.floor(cap * ratio))).filter(tier => tier < cap)
  return [...new Set(values)].map(concurrency => {
    const shards: number[] = []
    let remaining = concurrency
    while (remaining > 0) {
      const shard = Math.min(remaining, model.perKeyLimit)
      shards.push(shard)
      remaining -= shard
    }
    if (shards.length > binding.keyCount || shards.reduce((a, b) => a + b, 0) !== concurrency) {
      throw new PerfDomainError('permission_denied', 'tier exceeds authorized key shards')
    }
    return { requested: concurrency, concurrency, keyCount: binding.keyCount, shards }
  })
}

export class PerfExecutionRuntime {
  readonly binding: PerfBinding
  #closed = false
  readonly #records = new Map<string, PerfPlanMetadata>()
  readonly projection = (state: PerfProjectionState | undefined, event: SessionEvent): PerfProjectionState => {
    const previous = state ?? { plans: 0, latestCap: undefined }
    if (event.type !== 'tool/result' || event.data.message.isError || event.data.error !== undefined) return previous
    const meta = event.data.meta
    if (typeof meta !== 'object' || meta === null || !('domain' in meta) || meta.domain !== 'perf') return previous
    const result = perfPlanMetadataSchema.parse(meta)
    if (result.runId !== this.binding.runId || result.projectId !== this.binding.projectId
      || result.userId !== this.binding.userId || result.toolCallId !== event.data.message.toolCallId) {
      throw new PerfDomainError('permission_denied', 'projection does not belong to the permitted run')
    }
    return { plans: previous.plans + 1, latestCap: result.cap }
  }

  constructor(binding: PerfBinding) { this.binding = structuredClone(binding) }

  async create(binding: PerfBinding, raw: unknown, exec: ToolRunContext): Promise<PerfPlanMetadata> {
    if (this.#closed) throw new PerfDomainError('cancelled', 'performance runtime is closed')
    if (binding !== this.binding) throw new PerfDomainError('permission_denied', 'binding changed')
    if (exec.agent === undefined || (exec.agent as any).session.id !== binding.sessionId) {
      throw new PerfDomainError('permission_denied', 'Agent Session does not match binding')
    }
    if (!exec.callId || !exec.rootCallId) throw new PerfDomainError('permission_denied', 'native call attribution required')
    if (exec.signal.aborted) throw new PerfDomainError('cancelled', 'plan creation cancelled')
    if (!raw || typeof raw !== 'object' || Array.isArray(raw) || Object.keys(raw).some(key => key !== 'root')) {
      throw new PerfDomainError('invalid_input', 'root is the only optional output-root argument')
    }
    const requestedRoot = (raw as any).root
    if (requestedRoot !== undefined && (typeof requestedRoot !== 'string' || requestedRoot.trim().length === 0 || requestedRoot.length > 2048)) {
      throw new PerfDomainError('invalid_input', 'output root must be a bounded string')
    }
    if (requestedRoot !== undefined && requestedRoot.trim() !== binding.outputRoot) {
      throw new PerfDomainError('permission_denied', 'plan output root is fixed by the Host binding')
    }
    const tiers = guardedTiers(binding)
    const result = perfPlanMetadataSchema.parse({
      protocol: 'testlab.domain.v1', domain: 'perf', plugin: 'testlab-domain-perf',
      schema: 'perf/plan.v1', runId: binding.runId, projectId: binding.projectId, userId: binding.userId,
      toolCallId: exec.callId, rootCallId: exec.rootCallId, outcome: 'plan_created',
      modelId: binding.modelId, runner: binding.runner, keyCount: binding.keyCount, cap: guardedCap(binding),
      tiers, durationSeconds: binding.durationSeconds,
      view: { kind: 'perf-plan', mode: 'plan_only', remoteExecution: false, noCredentialsEmitted: true },
    })
    const callKey = digest(exec.callId)
    const previous = this.#records.get(callKey)
    if (previous) return previous
    const path = join(binding.outputRoot, 'perf-plan.json')
    await mkdir(dirname(path), { recursive: true })
    await writeFile(path, JSON.stringify({ ...result, outputRoot: path }, null, 2), { flag: 'wx' })
    this.#records.set(callKey, result)
    return result
  }

  async close(): Promise<void> { this.#closed = true }
}

export function parsePerfBindingFromClient(value: unknown): Readonly<PerfBinding> {
  return parsePerfBinding(value)
}

export async function registerPerfProjection(ctx: Context, runtime: PerfExecutionRuntime): Promise<() => Promise<void>> {
  const registry = ctx.get('sessionProjections', false)
  if (registry === undefined) throw new Error('performance projection registry is unavailable')
  const handle = await registry.register({
    key: PROJECTION_KEY, stateVersion: 1, init: () => ({ plans: 0, latestCap: undefined }),
    apply: runtime.projection,
    wire: { viewSchema: { type: 'object' }, view: (state: PerfProjectionState) => state },
  })
  return handle.dispose
}
