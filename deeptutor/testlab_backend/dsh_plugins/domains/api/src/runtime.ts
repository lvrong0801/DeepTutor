import { createHash } from 'node:crypto'
import { mkdir, writeFile } from 'node:fs/promises'
import { dirname, join } from 'node:path'
import type { SessionEvent } from '@deepseek-ai/dsh-session'
import type { ToolRunContext } from '@deepseek-ai/dsh-tools'
import type { Context } from '@deepseek-ai/cordis'
import {
  ApiDomainError, PROJECTION_KEY, requestResultSchema,
  type ApiProjectionState, type ApiRequestResult, type ApiRuntimeBinding, type ApiTarget,
} from './contracts.ts'

const SENSITIVE = /(?:auth|cookie|token|secret|passw|api.?key)/i
const RESPONSE_HEADERS = new Set(['content-type', 'content-length', 'x-request-id', 'x-correlation-id'])
const ALLOWED_HEADERS = new Set(['accept', 'content-type', 'idempotency-key', 'x-request-id'])
const ALLOWED_BODY_METHODS = new Set(['POST', 'PUT', 'PATCH'])

function digest(value: unknown): string {
  return createHash('sha256').update(JSON.stringify(value) ?? 'undefined').digest('hex')
}

function redact(value: unknown, key = ''): unknown {
  if (SENSITIVE.test(key)) return '[REDACTED]'
  if (Array.isArray(value)) return value.map(item => redact(item))
  if (value !== null && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value).filter(([_, child]) => child !== undefined)
      .map(([name, child]) => [name, redact(child, name)]))
  }
  return value ?? null
}

function redactedUrl(url: URL): string {
  const safe = new URL(url)
    for (const key of safe.searchParams.keys()) {
    if (SENSITIVE.test(key)) safe.searchParams.set(key, '[REDACTED]')
  }
  return safe.href
}

function matchesPath(pathname: string, prefix: string): boolean {
  if (prefix.endsWith('/')) return pathname.startsWith(prefix)
  return pathname === prefix || pathname.startsWith(prefix + '/')
}

/** Inputs cannot change ownership, target permissions or filesystem scope. */
export function authorizeRequest(binding: ApiRuntimeBinding, raw: unknown, exec: ToolRunContext): {
  method: string; url: URL; headers: Record<string, string>; body?: string; target: ApiTarget
} {
  if (exec.agent === undefined) throw new ApiDomainError('permission_denied', 'an owning Agent Session is required')
  const agent = exec.agent as typeof exec.agent & { session: { id: string }; ctx: unknown }
  if (agent.session.id !== binding.sessionId) {
    throw new ApiDomainError('permission_denied', 'Agent Session does not match its API runtime binding')
  }
  if (!exec.callId || !exec.rootCallId) throw new ApiDomainError('permission_denied', 'native call attribution is required')
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new ApiDomainError('invalid_input', 'HTTP request must be an object')
  const args = raw as Record<string, unknown>
  const method = typeof args.method === 'string' ? args.method.trim().toUpperCase() : ''
  const targetUrl = typeof args.url === 'string' ? args.url.trim() : ''
  if (!method || !targetUrl) throw new ApiDomainError('invalid_input', 'method and url are required')
  let url: URL
  try { url = new URL(targetUrl) } catch { throw new ApiDomainError('invalid_input', 'url must be absolute HTTP(S)') }
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.hash) {
    throw new ApiDomainError('invalid_input', 'url must be HTTP(S), without embedded credentials or fragment')
  }
  const target = binding.targets.find(item => new URL(item.origin).origin === url.origin
    && item.methods.includes(method as ApiTarget['methods'][number])
    && matchesPath(url.pathname, item.pathPrefix))
  if (!target) throw new ApiDomainError('permission_denied', 'origin, path or method is outside the bound API target')
  const inputHeaders = args.headers === undefined ? {} : args.headers
  if (!inputHeaders || typeof inputHeaders !== 'object' || Array.isArray(inputHeaders)) {
    throw new ApiDomainError('invalid_input', 'headers must be an object of strings')
  }
  const headers: Record<string, string> = {}
  for (const [name, value] of Object.entries(inputHeaders)) {
    if (typeof value !== 'string' || value.length > 8192) throw new ApiDomainError('invalid_input', 'header values must be bounded strings')
    const normalized = name.toLowerCase()
    if (SENSITIVE.test(normalized)) throw new ApiDomainError('permission_denied', 'credentials belong to the Host grant, not model arguments')
    if (!ALLOWED_HEADERS.has(normalized)) throw new ApiDomainError('invalid_input', `unsupported header: ${name}`)
    headers[normalized] = value
  }
  if (headers.accept !== undefined && /[\r\n]/.test(headers.accept)) throw new ApiDomainError('invalid_input', 'invalid Accept header')
  let body: string | undefined
  if (args.body !== undefined) {
    if (!ALLOWED_BODY_METHODS.has(method)) throw new ApiDomainError('invalid_input', `${method} must not have a body`)
    body = JSON.stringify(args.body)
    if (body.length > 65_536) throw new ApiDomainError('too_large', 'JSON request body exceeds 65536 bytes')
    headers['content-type'] = 'application/json'
  }
  return { method, url, headers, ...(body === undefined ? {} : { body }), target }
}

function responseHeaders(headers: Headers): Record<string, string> {
  return Object.fromEntries([...headers].filter(([name]) => RESPONSE_HEADERS.has(name))
    .map(([name, value]) => [name, value.slice(0, 8192)]))
}

export class ApiExecutionRuntime {
  readonly binding: ApiRuntimeBinding
  readonly #events: unknown[] = []
  readonly #records = new Map<string, ApiRequestResult>()
  readonly #requests = new Map<string, Promise<ApiRequestResult>>()
  readonly #controllers = new Set<AbortController>()
  #writable = Promise.resolve()
  #pendingWrites = 0
  #closed = false
  readonly projection = (state: ApiProjectionState | undefined, event: SessionEvent): ApiProjectionState => {
    const previous = state ?? { requests: [] }
    if (event.type !== 'tool/result' || event.data.message.isError || event.data.error !== undefined) return previous
    const meta = event.data.meta
    if (typeof meta !== 'object' || meta === null || !('domain' in meta) || meta.domain !== 'api') return previous
    const parsed = requestResultSchema.parse(meta)
    if (parsed.runId !== this.binding.runId || parsed.projectId !== this.binding.projectId
      || parsed.userId !== this.binding.userId || parsed.toolCallId !== event.data.message.toolCallId) {
      throw new ApiDomainError('permission_denied', 'projection ownership does not match the run binding')
    }
    return { requests: [...previous.requests, parsed].slice(-100) }
  }

  constructor(binding: ApiRuntimeBinding) {
    this.binding = structuredClone(binding)
  }

  async execute(binding: ApiRuntimeBinding, raw: unknown, exec: ToolRunContext): Promise<ApiRequestResult> {
    if (this.#closed) throw new ApiDomainError('cancelled', 'API runtime is closed')
    if (binding !== this.binding) throw new ApiDomainError('permission_denied', 'API runtime binding changed')
    const { method, url, headers, body } = authorizeRequest(binding, raw, exec)
    if (this.#requests.size >= binding.maxConcurrent) throw new ApiDomainError('unavailable', 'too many concurrent API requests')
    const callId = digest(exec.callId)
    const previous = this.#records.get(callId)
    if (previous) return previous
    if (this.#requests.has(callId)) return this.#requests.get(callId)!
    const task = this.#perform(method, url, headers, body, exec)
    this.#requests.set(callId, task)
    try { return await task } finally { this.#requests.delete(callId) }
  }

  async #perform(method: string, url: URL, requestHeaders: Record<string, string>,
    requestBody: string | undefined, exec: ToolRunContext): Promise<ApiRequestResult> {
    const started = performance.now()
    const controller = new AbortController()
    this.#controllers.add(controller)
    const abort = () => controller.abort(exec.signal.reason)
    if (exec.signal.aborted) abort()
    exec.signal.addEventListener('abort', abort, { once: true })
    let timer: NodeJS.Timeout | undefined
    try {
      const timeout = new Promise<never>((_, reject) => {
        timer = setTimeout(() => reject(new ApiDomainError('timeout', 'HTTP request exceeded the bound timeout')), this.binding.timeoutMs)
      })
      const response = await Promise.race([
        fetch(url, { method, headers: requestHeaders, ...(requestBody === undefined ? {} : { body: requestBody }),
          redirect: 'manual', signal: controller.signal }),
        timeout,
      ]) as Response
      if (response.status >= 300 && response.status < 400) {
        throw new ApiDomainError('redirect_denied', 'redirects are not followed; obtain a new authorized target')
      }
      const declared = Number(response.headers.get('content-length'))
      if (Number.isFinite(declared) && declared > this.binding.responseMaxBytes) {
        await response.body?.cancel()
        throw new ApiDomainError('too_large', 'response exceeds the bound byte limit')
      }
      const raw = await response.arrayBuffer()
      if (raw.byteLength > this.binding.responseMaxBytes) throw new ApiDomainError('too_large', 'response exceeds the bound byte limit')
      const text = new TextDecoder().decode(raw)
      let body: unknown = text
      const contentType = response.headers.get('content-type') ?? ''
      if (/application\/json|\+json/i.test(contentType)) {
        try { body = JSON.parse(text) } catch { /* public response remains bounded plain text */ }
      }
      return this.#commit(exec, method, url, requestHeaders, requestBody,
        response.status, contentType, Object.freeze(responseHeaders(response.headers)), redact(body), false, started)
    } catch (error) {
      if (error instanceof ApiDomainError) throw error
      if (exec.signal.aborted || this.#closed) throw new ApiDomainError('cancelled', 'request was cancelled')
      throw new ApiDomainError('unavailable', 'HTTP request could not be completed')
    } finally {
      exec.signal.removeEventListener('abort', abort)
      if (timer) clearTimeout(timer)
      this.#controllers.delete(controller)
    }
  }

  async #commit(exec: ToolRunContext, method: string, url: URL, headers: Record<string, string>,
    requestBody: string | undefined, statusCode: number, contentType: string,
    responseHeaders: Record<string, string>, body: unknown, bodyWasCapped: boolean, started: number): Promise<ApiRequestResult> {
    const callId = digest(exec.callId)
    const result = requestResultSchema.parse({
      protocol: 'testlab.domain.v1', domain: 'api', plugin: 'testlab-domain-api',
      schema: 'api/http-request.v1', runId: this.binding.runId, projectId: this.binding.projectId,
      userId: this.binding.userId, sessionSeq: -1, toolCallId: exec.callId, rootCallId: exec.rootCallId,
      method, url: redactedUrl(url), statusCode, outcome: 'http_response', elapsedMs: Math.round(performance.now() - started),
      contentType, headers: responseHeaders, body, truncated: bodyWasCapped,
      recordedAt: new Date().toISOString(), requestDigest: digest({ headers, body: requestBody ?? null }),
      view: { kind: 'api-http-request', path: url.pathname, ok: statusCode < 400, sourceOfTruth: 'actual_http' },
    })
    this.#records.set(callId, result)
    const path = join(dirname(this.binding.auditFile), `${callId}.jsonl`)
    this.#pendingWrites += 1
    this.#writable = this.#writable.then(async () => {
      await mkdir(dirname(path), { recursive: true })
      await writeFile(path, JSON.stringify(result) + '\n', { flag: 'wx' })
    })
    try { await this.#writable } finally { this.#pendingWrites -= 1 }
    return result
  }

  get state(): ApiProjectionState { return { requests: [...this.#records.values()].slice(-100) } }

  get auditWriteCount(): number { return this.#records.size }

  async close(): Promise<void> {
    if (this.#closed) return
    this.#closed = true
    for (const controller of this.#controllers) controller.abort()
    await this.#writable
    if (this.#pendingWrites !== 0) throw new ApiDomainError('unavailable', 'audit writer did not drain')
  }
}

export function projectionOf(runtime: ApiExecutionRuntime) {
  return runtime.projection
}

export async function registerProjectionOfApi(ctx: Context, runtime: ApiExecutionRuntime): Promise<() => Promise<void>> {
  const registry = ctx.get('sessionProjections', false)
  if (registry === undefined) throw new Error('native API projection registry is unavailable')
  const handle = await registry.register({
    key: PROJECTION_KEY, stateVersion: 1,
    init: () => ({ requests: [] }), apply: runtime.projection,
    wire: { viewSchema: { type: 'object' }, view: (state: ApiProjectionState) => state },
  })
  return handle.dispose
}

export function currentApiProjection(runtime: ApiExecutionRuntime): ApiProjectionState {
  return runtime.state
}
