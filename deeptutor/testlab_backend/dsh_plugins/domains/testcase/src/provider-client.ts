import { createHash, randomUUID } from 'node:crypto'
import {
  PROVIDER_PROTOCOL,
  TestcaseDomainError,
  canonicalJson,
  parseTestCase,
  providerReplySchema,
  type ProviderErrorCode,
  type ProviderReply,
  type ProviderRequest,
  type SessionRuntimeBinding,
  type TestCaseDto,
  type TestcaseOperation,
} from './contracts.ts'

const FAILURE_CODES = new Set<ProviderErrorCode>([
  'invalid_input', 'permission_denied', 'approval_required', 'not_found', 'conflict',
  'unavailable', 'timeout', 'cancelled', 'internal',
])

export class ProviderTransportError extends TestcaseDomainError {
  readonly writeOutcomeUnknown: boolean
  constructor(code: ProviderErrorCode, message: string, writeOutcomeUnknown = false) {
    super(message, code)
    this.name = 'ProviderTransportError'
    this.writeOutcomeUnknown = writeOutcomeUnknown
  }
}

export interface ProviderClientOptions {
  readonly endpoint: string
  readonly requestTimeoutMs: number
  readonly reconciliationTimeoutMs: number
  readonly authorize: (operation: TestcaseOperation) => Promise<{ authorization: string }>
  readonly fetch: typeof fetch
}

export interface ProviderSuccess {
  readonly outcome: 'committed'
  readonly testCase: TestCaseDto
}

export type UnresolvedOutcome = 'pending' | 'unknown'

function validatedEndpoint(value: string): URL {
  const url = new URL(value)
  const localHttp = url.protocol === 'http:' && ['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)
  if (url.protocol !== 'https:' && !localHttp) throw new TypeError('Provider endpoint must use HTTPS or loopback HTTP')
  if (url.username || url.password || url.search || url.hash) throw new TypeError('Provider endpoint must not carry credentials, query or fragment')
  return url
}

function headerSecret(value: string): string {
  if (!/^Bearer [A-Za-z0-9._~+/=-]{16,4096}$/.test(value)) throw new TypeError('Provider grant must be a bounded Bearer credential')
  return value
}

function deadlineSignal(signal: AbortSignal, timeoutMs: number): { signal: AbortSignal; cancel: () => void } {
  const timer = setTimeout(() => controller.abort(new Error('provider deadline')), timeoutMs)
  const controller = new AbortController()
  const abort = (): void => { controller.abort(signal.reason) }
  if (signal.aborted) abort()
  else signal.addEventListener('abort', abort, { once: true })
  return {
    signal: controller.signal,
    cancel: () => {
      clearTimeout(timer)
      signal.removeEventListener('abort', abort)
    },
  }
}

export function deterministicOperationKey(
  runId: string,
  rootCallId: string,
  operation: TestcaseOperation,
  args: unknown,
): string {
  const digest = createHash('sha256').update(canonicalJson({ runId, rootCallId, operation, args })).digest()
  // UUIDv8 carries an opaque digest, not a credential or model-controlled UUID.
  digest[6] = (digest[6]! & 0x0f) | 0x80
  digest[8] = (digest[8]! & 0x3f) | 0x80
  const hex = digest.toString('hex')
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20, 32)}`
}

/** HTTP transport for the platform's separately authenticated, operation-scoped Provider. */
export class TestcaseProviderClient {
  readonly #endpoint: string
  readonly #options: ProviderClientOptions

  constructor(options: ProviderClientOptions) {
    this.#endpoint = validatedEndpoint(options.endpoint).toString().replace(/\/$/, '')
    this.#options = options
  }

  async execute(
    binding: SessionRuntimeBinding,
    operation: TestcaseOperation,
    args: unknown,
    identity: { callId: string; rootCallId: string; signal: AbortSignal },
  ): Promise<ProviderSuccess> {
    const request = await this.#request(binding, operation, args, identity)
    try {
      const reply = await this.#post(request.request, identity.signal, this.#options.requestTimeoutMs, request.authorization)
      return this.#committed(binding, request, reply)
    } catch (error: unknown) {
      if (operation === 'testcase.case.lookup' || !(error instanceof ProviderTransportError) || !error.writeOutcomeUnknown) throw error
      if (this.#options.reconciliationTimeoutMs < 1) throw error
      // Exactly one reconciliation, including a definite pending reply.
      // A second timeout/unknown response is terminal; no reconciliation loop.
      try {
        const reply = await this.#post(request.request, identity.signal, this.#options.reconciliationTimeoutMs, request.authorization, false)
        return this.#committed(binding, request, reply)
      } catch (readbackError: unknown) {
        const original = error.code
        const readback = readbackError instanceof TestcaseDomainError ? readbackError.code : 'unavailable'
        throw new ProviderTransportError(
          readback === 'cancelled' || original === 'cancelled' ? 'cancelled' : original === 'timeout' ? 'timeout' : 'unavailable',
          '[write_outcome_unknown] Provider outcome is unresolved; the original idempotency key must be reconciled before retrying',
          true,
        )
      }
    }
  }

  async #request(
    binding: SessionRuntimeBinding,
    operation: TestcaseOperation,
    args: unknown,
    identity: { callId: string; rootCallId: string; signal: AbortSignal },
  ): Promise<{ request: ProviderRequest; authorization: string }> {
    if (identity.signal.aborted) throw new ProviderTransportError('cancelled', '[cancelled] Provider call was cancelled before dispatch')
    const authorization = headerSecret((await this.#options.authorize(operation)).authorization)
    return {
      request: {
        protocol: PROVIDER_PROTOCOL,
        requestId: randomUUID(),
        toolCallId: identity.callId,
        // A retry of the same native call must read back the same write. The
        // Host's explicit-entry guard rejects replayed model conversations;
        // requestId remains an independent correlation ID, not an ownership key.
        idempotencyKey: deterministicOperationKey(binding.runId, identity.rootCallId, operation, args),
        binding: {
          runId: binding.runId, sessionId: binding.sessionId, domain: binding.domain,
          projectId: binding.projectId, userId: binding.userId,
        },
        operation,
        arguments: JSON.parse(canonicalJson(args)) as unknown,
      },
      authorization,
    }
  }

  #committed(
    binding: SessionRuntimeBinding,
    request: { request: ProviderRequest },
    reply: ProviderReply,
  ): ProviderSuccess {
    if (reply.requestId !== request.request.requestId || reply.outcome !== 'committed') {
      throw new ProviderTransportError('timeout', '[write_outcome_unknown] Provider did not return a committed result for the original request', true)
    }
    return { outcome: 'committed', testCase: parseTestCase(reply.testCase, binding.projectId) }
  }

  async #post(
    request: ProviderRequest,
    signal: AbortSignal,
    timeoutMs: number,
    authorization: string,
    unresolvedIsError = true,
  ): Promise<ProviderReply> {
    const deadline = deadlineSignal(signal, timeoutMs)
    try {
      const response = await this.#options.fetch(`${this.#endpoint}/v1/domains/testcase/operations`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'application/json', Authorization: authorization },
        body: JSON.stringify(request),
        redirect: 'error',
        signal: deadline.signal,
      })
      if (!response.ok) {
        const code = await responseErrorCode(response)
        const writeOutcomeUnknown = request.operation !== 'testcase.case.lookup' && (response.status === 408 || response.status === 429 || response.status >= 500)
        throw new ProviderTransportError(code, `[${code}] Provider rejected the requested operation`, writeOutcomeUnknown)
      }
      const body = await boundedJson(response)
      const reply = providerReplySchema.safeParse(body)
      if (!reply.success) throw new ProviderTransportError('internal', 'Provider returned an invalid response protocol', request.operation !== 'testcase.case.lookup')
      if (reply.data.requestId !== request.requestId) {
        throw new ProviderTransportError('internal', 'Provider response correlation does not match the request', request.operation !== 'testcase.case.lookup')
      }
      if (unresolvedIsError && reply.data.outcome !== 'committed') {
        throw new ProviderTransportError('timeout', `[write_outcome_unknown] Provider returned ${reply.data.outcome}; no saved fact was produced`, true)
      }
      return reply.data
    } catch (error: unknown) {
      if (error instanceof TestcaseDomainError) throw error
      if (signal.aborted) {
        throw new ProviderTransportError('cancelled', '[cancelled] Provider wait was cancelled; write outcome may be unknown', request.operation !== 'testcase.case.lookup')
      }
      if (deadline.signal.aborted) {
        throw new ProviderTransportError('timeout', '[timeout] Provider deadline expired; write outcome may be unknown', request.operation !== 'testcase.case.lookup')
      }
      throw new ProviderTransportError('unavailable', '[unavailable] Provider transport failed; write outcome may be unknown', request.operation !== 'testcase.case.lookup')
    } finally {
      deadline.cancel()
    }
  }
}

async function boundedText(response: Response): Promise<string> {
  const length = response.headers.get('Content-Length')
  if (length !== null && Number(length) > 1_048_576) throw new ProviderTransportError('internal', 'Provider response exceeds the one-megabyte limit')
  const text = await response.text()
  if (text.length > 1_048_576) throw new ProviderTransportError('internal', 'Provider response exceeds the one-megabyte limit')
  return text
}

async function boundedJson(response: Response): Promise<unknown> {
  const contentType = response.headers.get('Content-Type') ?? ''
  if (!/^application\/json(?:\s*;|\s*$)/i.test(contentType)) throw new ProviderTransportError('internal', 'Provider response is not JSON')
  try { return JSON.parse(await boundedText(response)) as unknown } catch {
    throw new ProviderTransportError('internal', 'Provider response JSON could not be parsed')
  }
}

async function responseErrorCode(response: Response): Promise<ProviderErrorCode> {
  let code: ProviderErrorCode = response.status === 401 || response.status === 403 ? 'permission_denied'
    : response.status === 404 ? 'not_found'
      : response.status === 409 || response.status === 422 ? 'conflict'
        : response.status === 400 ? 'invalid_input'
          : response.status === 408 ? 'timeout' : response.status === 499 ? 'cancelled' : 'unavailable'
  try {
    const body = await boundedJson(response) as { error?: { code?: unknown } }
    if (typeof body.error?.code === 'string' && FAILURE_CODES.has(body.error.code as ProviderErrorCode)) code = body.error.code as ProviderErrorCode
  } catch {
    // Response details are intentionally not forwarded to the model or the durable log.
  }
  return code
}
