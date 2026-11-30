import { z } from 'zod'

export const PLUGIN_ID = 'testlab-domain-testcase'
export const DOMAIN_ID = 'testcase'
export const PROVIDER_PROTOCOL = 'testlab.provider.v1'
export const DOMAIN_PROTOCOL = 'testlab.domain.v1'
export const RUNTIME_PROTOCOL = 'testlab.runtime.v1'
export const TESTCASE_SCHEMA = 'testcase/chat-turn.v1'
export const PROJECTION_KEY = 'testcase'
export const PROJECTION_VERSION = 1

export const PRIORITIES = ['low', 'medium', 'high', 'critical'] as const
export const CASE_STATES = ['new', 'review_pending', 'reviewed', 'not_run', 'passed', 'failed', 'blocked', 'skipped'] as const
export const CASE_TYPES = ['acceptance', 'accessibility', 'compatibility', 'destructive', 'functional', 'other', 'performance', 'regression', 'security', 'smoke_sanity', 'usability'] as const
export const AUTOMATION_STATES = ['not_automated', 'automated', 'in_progress', 'obsolete'] as const
export const TEMPLATES = ['test_case', 'test_case_bdd'] as const
export const TOOL_NAMES = ['testcase_case_lookup', 'testcase_case_create', 'testcase_case_update'] as const

export type TestcaseOperation = 'testcase.case.lookup' | 'testcase.case.create' | 'testcase.case.update'
export type ProviderErrorCode = 'invalid_input' | 'permission_denied' | 'approval_required' | 'not_found' | 'conflict' | 'unavailable' | 'timeout' | 'cancelled' | 'internal'

const identifier = z.string().trim().min(1).max(128)
export type JsonValue = string | number | boolean | null | JsonValue[] | { [key: string]: JsonValue }
const jsonValueSchema: z.ZodType<JsonValue> = z.lazy(() => z.union([
  z.string(), z.number().finite(), z.boolean(), z.null(),
  z.array(jsonValueSchema), z.record(z.string(), jsonValueSchema),
]))
const optionalText = (max: number) => z.string().max(max).nullable()
const safeJsonText = (value: unknown): string => {
  try { return JSON.stringify(value) ?? 'unserializable provider detail' } catch { return 'unserializable provider detail' }
}

/** Trimmed input, preserving explicit nulls for replacement fields. */
export function cleanText(value: string | null | undefined, field: string, max: number): string | null | undefined {
  if (value === null || value === undefined) return value
  const trimmed = value.trim()
  if (trimmed.length === 0) throw new TestcaseDomainError(`[invalid_input] ${field} must not be blank`)
  if (trimmed.length > max) throw new TestcaseDomainError(`[invalid_input] ${field} exceeds ${max} characters`)
  return trimmed
}

export class TestcaseDomainError extends Error {
  readonly code: ProviderErrorCode | 'protocol_error' | 'write_outcome_unknown'
  constructor(message: string, code: ProviderErrorCode | 'protocol_error' | 'write_outcome_unknown' = 'internal') {
    super(message)
    this.name = 'TestcaseDomainError'
    this.code = code
  }
}

export const testStepSchema = z.strictObject({
  id: z.string().min(1).max(128),
  step_number: z.number().int().min(1).max(100),
  action: z.string().min(1).max(4000),
  expected_result: optionalText(4000),
})

/** Exactly the supported TestCaseInfo white list. No ORM-only dataset or extra keys. */
export const testCaseSchema = z.strictObject({
  id: identifier,
  identifier: z.string().min(1).max(128),
  project_id: identifier,
  folder_id: identifier.nullable(),
  name: z.string().trim().min(1).max(500),
  description: optionalText(20_000),
  preconditions: optionalText(20_000),
  priority: z.enum(PRIORITIES),
  state: z.enum(CASE_STATES),
  test_case_type: z.enum(CASE_TYPES),
  template: z.enum(TEMPLATES),
  feature: optionalText(20_000),
  scenario: optionalText(20_000),
  background: optionalText(20_000),
  automation_status: z.enum(AUTOMATION_STATES),
  custom_fields: z.record(z.string(), jsonValueSchema).nullable(),
  issues: z.array(jsonValueSchema).nullable(),
  owner_id: identifier.nullable(),
  created_by: identifier,
  last_updated_by: identifier.nullable(),
  version: z.number().int().min(1),
  created_at: z.string().datetime({ offset: true }).nullable(),
  updated_at: z.string().datetime({ offset: true }).nullable(),
  steps: z.array(testStepSchema).max(100),
  tags: z.array(z.string().trim().min(1).max(100)).max(100),
})

export type TestCaseDto = z.infer<typeof testCaseSchema>

export function parseTestCase(value: unknown, projectId: string): TestCaseDto {
  const result = testCaseSchema.safeParse(value)
  if (!result.success) {
    throw new TestcaseDomainError('Provider returned an invalid TestCaseInfo contract', 'protocol_error')
  }
  if (result.data.project_id !== projectId) {
    throw new TestcaseDomainError('Provider returned a case outside the bound project', 'protocol_error')
  }
  if (result.data.template === 'test_case' && result.data.steps.some(step => step.action.trim().length === 0)) {
    throw new TestcaseDomainError('Provider returned a regular case without executable steps', 'protocol_error')
  }
  return result.data
}

export const lookupArgumentsSchema = z.strictObject({ id: identifier.optional(), identifier: identifier.optional() })
  .refine(args => (args.id === undefined) !== (args.identifier === undefined), 'supply exactly one of id or identifier')
export type LookupArguments = z.infer<typeof lookupArgumentsSchema>

const inputStep = z.strictObject({ step: z.string().trim().min(1).max(4000), result: z.string().trim().min(1).max(4000).nullable().optional() })
const createArgumentShape = {
  name: z.string().trim().min(1).max(500),
  description: z.string().max(20_000).nullable().optional(),
  preconditions: z.string().max(20_000).nullable().optional(),
  priority: z.enum(PRIORITIES).default('medium'),
  status: z.enum(CASE_STATES).default('new'),
  case_type: z.enum(CASE_TYPES).default('functional'),
  template: z.enum(TEMPLATES).default('test_case'),
  test_case_steps: z.array(inputStep).min(1).max(100).optional(),
  feature: z.string().max(20_000).nullable().optional(),
  scenario: z.string().max(20_000).nullable().optional(),
  background: z.string().max(20_000).nullable().optional(),
  automation_status: z.enum(AUTOMATION_STATES).default('not_automated'),
  custom_fields: z.record(z.string(), jsonValueSchema).nullable().optional(),
  issues: z.array(jsonValueSchema).nullable().optional(),
  tags: z.array(z.string().trim().min(1).max(100)).max(100).default([]),
} as const

function validateTemplate(args: {
  name: string
  template: typeof TEMPLATES[number]
  test_case_steps?: unknown[] | undefined
  feature?: string | null | undefined
  scenario?: string | null | undefined
  background?: string | null | undefined
}): void {
  if (args.name.trim().length === 0) throw new TestcaseDomainError('[invalid_input] name must not be blank', 'invalid_input')
  if (args.template === 'test_case') {
    if ((args.test_case_steps?.length ?? 0) === 0) {
      throw new TestcaseDomainError('[invalid_input] a regular test case requires executable steps', 'invalid_input')
    }
    if (args.feature !== undefined || args.scenario !== undefined || args.background !== undefined) {
      throw new TestcaseDomainError('[invalid_input] BDD fields require the test_case_bdd template', 'invalid_input')
    }
  } else {
    if (!args.feature?.trim() || !args.scenario?.trim()) {
      throw new TestcaseDomainError('[invalid_input] a BDD case requires non-empty feature and scenario', 'invalid_input')
    }
  }
}

export const createArgumentsSchema = z.strictObject(createArgumentShape).superRefine((args, ctx) => {
  try { validateTemplate(args) } catch (error: unknown) {
    ctx.addIssue({ code: 'custom', message: error instanceof Error ? error.message : safeJsonText(error) })
  }
}).transform(args => ({
  ...args,
  ...args.test_case_steps === undefined ? {} : {
    test_case_steps: args.test_case_steps.map(step => ({ step: step.step, result: step.result ?? null })),
  },
}))
export type CreateArguments = z.infer<typeof createArgumentsSchema>

export const updateArgumentsSchema = z.strictObject({
  id: identifier,
  expected_version: z.number().int().min(1),
  folder_id: z.never().optional(),
  name: createArgumentShape.name.optional(),
  description: createArgumentShape.description,
  preconditions: createArgumentShape.preconditions,
  priority: z.enum(PRIORITIES).optional(),
  status: z.enum(CASE_STATES).optional(),
  case_type: z.enum(CASE_TYPES).optional(),
  test_case_steps: createArgumentShape.test_case_steps,
  feature: createArgumentShape.feature,
  scenario: createArgumentShape.scenario,
  background: createArgumentShape.background,
  automation_status: z.enum(AUTOMATION_STATES).optional(),
  custom_fields: createArgumentShape.custom_fields,
  issues: createArgumentShape.issues,
  tags: z.array(z.string().trim().min(1).max(100)).max(100).optional(),
}).superRefine((args, ctx) => {
  const changes = Object.keys(args).filter(key => !['id', 'expected_version'].includes(key))
  if (changes.length === 0) ctx.addIssue({ code: 'custom', message: 'at least one replacement field is required' })
  if ('folder_id' in args) ctx.addIssue({ code: 'custom', message: 'test cases cannot be moved by update', path: ['folder_id'] })
  if (args.name === '') ctx.addIssue({ code: 'custom', message: 'name must not be blank', path: ['name'] })
  if (args.test_case_steps?.length === 0) ctx.addIssue({ code: 'custom', message: 'replacement steps cannot be empty', path: ['test_case_steps'] })
}).transform(args => ({
  ...args,
  ...args.test_case_steps === undefined ? {} : {
    test_case_steps: args.test_case_steps.map(step => ({ step: step.step, result: step.result ?? null })),
  },
}))
export type UpdateArguments = z.infer<typeof updateArgumentsSchema>

export const providerRequestSchema = z.strictObject({
  protocol: z.literal(PROVIDER_PROTOCOL),
  requestId: z.uuid(),
  toolCallId: z.string().min(1).max(256),
  idempotencyKey: z.uuid(),
  binding: z.strictObject({ runId: identifier, sessionId: identifier, domain: z.literal(DOMAIN_ID), projectId: identifier, userId: identifier }),
  operation: z.enum(['testcase.case.lookup', 'testcase.case.create', 'testcase.case.update', 'testcase.case.reconcile']),
  arguments: z.unknown(),
})
export type ProviderRequest = z.infer<typeof providerRequestSchema>

export const providerReplySchema = z.discriminatedUnion('outcome', [
  z.strictObject({ protocol: z.literal(PROVIDER_PROTOCOL), requestId: z.uuid(), outcome: z.literal('committed'), testCase: z.unknown() }),
  z.strictObject({ protocol: z.literal(PROVIDER_PROTOCOL), requestId: z.uuid(), outcome: z.literal('pending'), operation: z.string().min(1), idempotencyKey: z.uuid() }),
  z.strictObject({ protocol: z.literal(PROVIDER_PROTOCOL), requestId: z.uuid(), outcome: z.literal('unknown'), operation: z.string().min(1), idempotencyKey: z.uuid() }),
])
export type ProviderReply = z.infer<typeof providerReplySchema>
export type ProviderResponse = { outcome: 'committed'; response: { testCase: TestCaseDto } } | { outcome: 'pending' | 'unknown' }

export const runtimeBindingSchema = z.strictObject({
  protocol: z.literal(RUNTIME_PROTOCOL),
  domain: z.literal(DOMAIN_ID),
  runId: identifier,
  sessionId: identifier,
  projectId: identifier,
  userId: identifier,
})
export type SessionRuntimeBinding = z.infer<typeof runtimeBindingSchema>

export const sessionBindingSchema = z.strictObject({ metadata: runtimeBindingSchema, sessionIds: z.array(identifier).min(1).max(1) })
export const domainBindingSchema = z.strictObject({
  bindings: z.array(sessionBindingSchema).min(1).max(256),
  provider: z.strictObject({ id: identifier, endpoint: z.url(), requestTimeoutMs: z.number().int().min(100).max(60_000).default(15_000), reconciliationTimeoutMs: z.number().int().min(0).max(10_000).default(2000) }),
  bridge: z.strictObject({ endpoint: z.url(), requestTimeoutMs: z.number().int().min(100).max(10_000), queueLimit: z.number().int().min(1).max(128).default(32) }).optional(),
})
export type DomainBinding = z.infer<typeof domainBindingSchema>
export type DomainConfig = DomainBinding & {
  readonly authorize?: (operation: TestcaseOperation) => Promise<{ authorization: string }>
  readonly bridgeAuthorization?: string
  readonly fetch?: typeof fetch
}

/** One operation record's presentation payload. This is retained inside native tool/result.meta. */
export interface TestcaseOperationMeta {
  readonly protocol: typeof DOMAIN_PROTOCOL
  readonly domain: typeof DOMAIN_ID
  readonly plugin: typeof PLUGIN_ID
  readonly runId: string
  readonly schema: typeof TESTCASE_SCHEMA
  readonly eventType: 'testcase/case.read' | 'testcase/case.saved'
  readonly operation: TestcaseOperation
  readonly argument_digest: string
  readonly sessionSeq: -1
  readonly toolCallId: string
  readonly rootCallId: string
  readonly correlationId: string
  readonly recordedAt: string
  readonly data: { readonly testCase: TestCaseDto }
  readonly view: TestcaseView
}

export interface TestcaseView {
  readonly kind: 'testcase-case'
  readonly eventType: 'testcase/case.read' | 'testcase/case.saved'
  readonly operation: TestcaseOperation
  readonly testCase: TestCaseDto
  readonly sourceOfTruth: 'postgresql'
  readonly recorded: 'in_memory_committed'
}

export const viewSchema: z.ZodType<TestcaseView> = z.strictObject({
  kind: z.literal('testcase-case'),
  eventType: z.enum(['testcase/case.read', 'testcase/case.saved']),
  operation: z.enum(['testcase.case.lookup', 'testcase.case.create', 'testcase.case.update']),
  testCase: testCaseSchema,
  sourceOfTruth: z.literal('postgresql'),
  recorded: z.literal('in_memory_committed'),
})

export interface TestcaseOperationRecord {
  readonly seq: number
  readonly eventType: 'testcase/case.read' | 'testcase/case.saved'
  readonly operation: TestcaseOperation
  readonly toolCallId: string
  readonly rootCallId: string
  readonly testCase: TestCaseDto
}

export const operationRecordSchema: z.ZodType<TestcaseOperationRecord> = z.strictObject({
  seq: z.number().int().min(0), eventType: z.enum(['testcase/case.read', 'testcase/case.saved']),
  operation: z.enum(['testcase.case.lookup', 'testcase.case.create', 'testcase.case.update']),
  toolCallId: z.string().min(1), rootCallId: z.string().min(1), testCase: testCaseSchema,
})

export const testcaseStateSchema = z.strictObject({
  schema: z.literal(TESTCASE_SCHEMA),
  latestSaved: testCaseSchema.nullable(),
  records: z.array(operationRecordSchema),
  counts: z.strictObject({ reads: z.number().int().nonnegative(), saves: z.number().int().nonnegative() }),
})
export type TestcaseProjectionState = z.infer<typeof testcaseStateSchema>
export const testCaseViewSchema = z.strictObject({
  latestSaved: testCaseSchema.nullable(),
  counts: z.strictObject({ reads: z.number().int().nonnegative(), saves: z.number().int().nonnegative() }),
})
export type TestcaseSummaryView = z.infer<typeof testCaseViewSchema>

// DSH-specific SessionProjectionMap augmentation lives in dsh/events.ts.
export const domainRecordSchema = z.strictObject({
  protocol: z.literal(DOMAIN_PROTOCOL), domain: z.literal(DOMAIN_ID), plugin: z.literal(PLUGIN_ID),
  runId: identifier,
  eventType: z.enum(['testcase/case.read', 'testcase/case.saved']), schema: z.literal(TESTCASE_SCHEMA),
  toolCallId: identifier,   correlationId: identifier, rootCallId: identifier,
  operation: z.enum(['testcase.case.lookup', 'testcase.case.create', 'testcase.case.update']),
  argument_digest: z.string().regex(/^[0-9a-f]{64}$/),
  sessionSeq: z.literal(-1),
  recordedAt: z.string().datetime({ offset: true }),
  data: z.strictObject({ testCase: testCaseSchema }), view: viewSchema,
}).superRefine((meta, ctx) => {
  const matchesOperation = meta.eventType === 'testcase/case.read'
    ? meta.operation === 'testcase.case.lookup'
    : meta.operation === 'testcase.case.create' || meta.operation === 'testcase.case.update'
  if (meta.correlationId !== meta.rootCallId || meta.view.eventType !== meta.eventType
    || meta.view.operation !== meta.operation || !matchesOperation
    || canonicalJson(meta.view.testCase) !== canonicalJson(meta.data.testCase)) {
    ctx.addIssue({ code: 'custom', message: 'domain record attribution, operation or view does not match' })
  }
})
// The normalized observation type is exported by ports.ts.

export const sessionObservationSchema = domainRecordSchema.and(z.strictObject({
  seq: z.number().int().min(0),
  projectionKey: z.literal(PROJECTION_KEY),
  stateVersion: z.literal(PROJECTION_VERSION),
}))
/** Native committed record plus its position; Session identity is not in SessionEvent. */
export type TestcaseSessionObservation = z.infer<typeof sessionObservationSchema>
export const domainEnvelopeWithVersionSchema = sessionObservationSchema.and(z.strictObject({
  sessionId: identifier,
}))
export type TestcaseDomainEnvelope = z.infer<typeof domainEnvelopeWithVersionSchema>

export function createSessionObservation(meta: TestcaseOperationMeta, seq: number): TestcaseSessionObservation {
  return sessionObservationSchema.parse({
    ...meta, seq, projectionKey: PROJECTION_KEY, stateVersion: PROJECTION_VERSION,
  })
}

export function createDomainEnvelope(meta: TestcaseOperationMeta, sessionId: string, seq: number): TestcaseDomainEnvelope {
  return domainEnvelopeWithVersionSchema.parse({
    ...createSessionObservation(meta, seq), sessionId,
  })
}

export const domainAckSchema = z.strictObject({
  protocol: z.literal(DOMAIN_PROTOCOL), accepted: z.literal(true), runId: identifier, sessionId: identifier,
  seq: z.number().int().min(0),
}).strict()
export type TestcaseDomainAck = z.infer<typeof domainAckSchema>

// Engine-specific native tool-result parsing lives in dsh/events.ts.

export interface ExecutionIdentity {
  readonly callId: string
  readonly rootCallId: string
  readonly sessionId: string
  readonly signal: AbortSignal
}

// DSH ToolRunContext is deliberately not exposed by the stable contract API.

export function canonicalJson(value: unknown): string {
  const order = (item: unknown): unknown => {
    if (Array.isArray(item)) return item.map(order)
    if (typeof item === 'object' && item !== null) {
      return Object.fromEntries(Object.entries(item).sort(([left], [right]) => left.localeCompare(right)).map(([key, child]) => [key, order(child)]))
    }
    return item
  }
  return safeJsonText(order(value))
}

/** Host-facing diagnostics; its concrete logger is supplied by the engine adapter. */
export type TestcaseDiagnostics = (message: string) => void
