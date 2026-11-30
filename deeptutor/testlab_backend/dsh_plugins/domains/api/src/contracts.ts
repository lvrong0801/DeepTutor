import { z } from 'zod'

export const PLUGIN_ID = 'testlab-domain-api'
export const DOMAIN_ID = 'api'
export const DOMAIN_PROTOCOL = 'testlab.domain.v1'
export const RUNTIME_PROTOCOL = 'testlab.api.runtime.v1'
export const REQUEST_SCHEMA = 'api/http-request.v1'
export const PROJECTION_KEY = 'api-test'
export const PROJECTION_VERSION = 1
export const METHODS = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'] as const

const identifier = z.string().trim().min(1).max(128)
export type JsonValue = string | number | boolean | null | JsonValue[] | { [key: string]: JsonValue }
const jsonValue: z.ZodType<JsonValue> = z.lazy(() => z.union([
  z.string(), z.number().finite(), z.boolean(), z.null(),
  z.array(jsonValue), z.record(z.string(), jsonValue),
]))
const origin = z.url().max(2048).refine(value => {
  const target = new URL(value)
  return ['http:', 'https:'].includes(target.protocol)
    && !target.username && !target.password && !target.search && !target.hash
}, 'API target must be an HTTP origin without credentials, query or fragment')
const method = z.enum(METHODS)
const targetSchema = z.strictObject({
  origin,
  pathPrefix: z.string().min(1).max(2048).refine(value => value.startsWith('/'), 'path must be absolute'),
  methods: z.array(method).min(1).max(METHODS.length).refine(values => new Set(values).size === values.length, 'methods must be unique'),
})
export const runtimeBindingSchema = z.strictObject({
  protocol: z.literal(RUNTIME_PROTOCOL),
  runId: identifier,
  projectId: identifier,
  userId: identifier,
  sessionId: identifier,
  auditFile: z.string().trim().min(1).max(2048),
  targets: z.array(targetSchema).min(1).max(8),
  timeoutMs: z.number().int().min(100).max(30_000).default(5_000),
  scenarios: z.array(z.strictObject({
    scenarioId: z.uuid(), projectId: identifier,
  })).default([]),
  responseMaxBytes: z.number().int().min(1024).max(1_048_576).default(65_536),
  maxConcurrent: z.number().int().min(1).max(4).default(2),
})
export type ApiRuntimeBinding = z.infer<typeof runtimeBindingSchema>
export type ApiTarget = z.infer<typeof targetSchema>
export type ApiMethod = z.infer<typeof method>
export type ApiProjectionState = { requests: readonly ApiRequestResult[] }

export const requestResultSchema = z.strictObject({
  protocol: z.literal(DOMAIN_PROTOCOL), domain: z.literal(DOMAIN_ID), plugin: z.literal(PLUGIN_ID),
  schema: z.literal(REQUEST_SCHEMA), runId: identifier, projectId: identifier, userId: identifier,
  sessionSeq: z.number().int().min(-1), toolCallId: identifier, rootCallId: identifier,
  method, url: z.url(), statusCode: z.number().int().min(100).max(599),
  outcome: z.literal('http_response'), elapsedMs: z.number().int().min(0),
  contentType: z.string().max(512), headers: z.record(z.string(), z.string().max(8192)),
  body: jsonValue, truncated: z.boolean(), recordedAt: z.iso.datetime(),
  requestDigest: z.string().regex(/^[0-9a-f]{64}$/),
  view: z.strictObject({
    kind: z.literal('api-http-request'), path: z.string(), ok: z.boolean(), sourceOfTruth: z.literal('actual_http'),
  }),
})
export type ApiRequestResult = z.infer<typeof requestResultSchema>

export class ApiDomainError extends Error {
  readonly code: 'invalid_input' | 'permission_denied' | 'redirect_denied' | 'too_large' | 'timeout' | 'cancelled' | 'unavailable'
  constructor(code: ApiDomainError['code'], message: string) {
    super(`[${code}] ${message}`)
    this.name = 'ApiDomainError'
    this.code = code
  }
}



export function parseRuntimeBinding(value: unknown): Readonly<ApiRuntimeBinding> {
  return Object.freeze(runtimeBindingSchema.parse(value))
}

export function projectionObservations(events: readonly ApiRequestResult[]): ApiProjectionState {
  return { requests: events.slice(-100) }
}
