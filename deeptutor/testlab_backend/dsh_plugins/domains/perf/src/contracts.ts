import { z } from 'zod'

export const DOMAIN_ID = 'perf'
export const PLUGIN_ID = 'testlab-domain-perf'
export const DOMAIN_PROTOCOL = 'testlab.domain.v1'
export const RUNTIME_PROTOCOL = 'testlab.perf.runtime.v1'
export const PLAN_SCHEMA = 'perf/plan.v1'
export const PROJECTION_KEY = 'perf-plans'
export const MODELS = {
  'Deepseek-V4.1-Flash': { totalLimit: 1024, perKeyLimit: 256 },
  'GLM-5.3': { totalLimit: 512, perKeyLimit: 256 },
  'Kimi-K3': { totalLimit: 128, perKeyLimit: 64 },
  'Qwen3.8-27B': { totalLimit: 256, perKeyLimit: 128 },
} as const

const identifier = z.string().trim().min(1).max(128)
export const runtimeBindingSchema = z.strictObject({
  protocol: z.literal(RUNTIME_PROTOCOL), runId: identifier,
  projectId: identifier, userId: identifier, sessionId: identifier,
  modelId: z.enum(Object.keys(MODELS) as [keyof typeof MODELS]),
  keyCount: z.number().int().min(1).max(8),
  runner: z.literal('aliyun-pressure-host'),
  tiers: z.array(z.number().int().min(1)).min(1).max(100),
  purpose: z.enum(['baseline', 'choke']).default('baseline'),
  outputRoot: z.string().trim().min(1).max(2048),
  durationSeconds: z.number().int().min(1).max(1800).default(180),
})
export type PerfBinding = z.infer<typeof runtimeBindingSchema>

export const perfPlanMetadataSchema = z.strictObject({
  protocol: z.literal(DOMAIN_PROTOCOL), domain: z.literal(DOMAIN_ID), plugin: z.literal(PLUGIN_ID),
  schema: z.literal(PLAN_SCHEMA), runId: identifier, projectId: identifier, userId: identifier,
  toolCallId: identifier, rootCallId: identifier, outcome: z.literal('plan_created'),
  modelId: z.string(), runner: z.literal('aliyun-pressure-host'),
  keyCount: z.number().int().min(1), cap: z.number().int().min(1),
  tiers: z.array(z.strictObject({
    requested: z.number().int().min(1), concurrency: z.number().int().min(1),
    keyCount: z.number().int().min(1),
    shards: z.array(z.number().int().min(1)),
  })),
  durationSeconds: z.number().int().min(1),
  view: z.strictObject({
    kind: z.literal('perf-plan'), mode: z.literal('plan_only'),
    remoteExecution: z.literal(false), noCredentialsEmitted: z.literal(true),
  }),
})
export type PerfPlanMetadata = z.infer<typeof perfPlanMetadataSchema>
export type PerfProjectionState = { plans: number; latestCap: number | undefined }

export class PerfDomainError extends Error {
  readonly code: 'invalid_input' | 'permission_denied' | 'cancelled'
  constructor(code: PerfDomainError['code'], message: string) {
    super(`[${code}] ${message}`)
    this.name = 'PerfDomainError'
    this.code = code
  }
}

export function parsePerfBinding(value: unknown): Readonly<PerfBinding> {
  return Object.freeze(runtimeBindingSchema.parse(value))
}
