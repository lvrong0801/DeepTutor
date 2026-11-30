import { defineTool, type InferValue, type ParameterPropertySpec, type ValueSchemaSpec } from '@deepseek-ai/dsh-tools'
import type { ToolDefinition, ToolRunContext } from '@deepseek-ai/dsh-tools'
// Engine DSL and schema conversion are confined to this file.
import {
  PLUGIN_ID, DOMAIN_ID, DOMAIN_PROTOCOL, RUNTIME_PROTOCOL, TESTCASE_SCHEMA,
  AUTOMATION_STATES, CASE_STATES, CASE_TYPES, PRIORITIES, TEMPLATES,
  createArgumentsSchema, lookupArgumentsSchema, updateArgumentsSchema,
  type CreateArguments, type LookupArguments, type TestcaseOperation,
  type TestcaseOperationMeta, type UpdateArguments,
} from '../contracts.ts'
import { createHash } from 'node:crypto'
import { canonicalJson } from '../contracts.ts'
import type { SessionBindingRegistry } from '../runtime.ts'
import type { TestcaseProviderPort } from '../ports.ts'
import { executionIdentity } from './events.ts'
import type { JsonValue } from '../contracts.ts'
import { TestcaseDomainError } from '../contracts.ts'

interface ToolTransport {
  readonly bindings: SessionBindingRegistry
  readonly provider: TestcaseProviderPort
  readonly now: () => string
}

/** Requiredness belongs to the property node, never to an individual union branch. */
const nullable = <T extends ValueSchemaSpec>(schema: T): {
  oneOf: readonly [T, { type: 'null' }]
  required: true
} => ({ oneOf: [schema, { type: 'null' }], required: true })

const optionalNullable = <T extends ValueSchemaSpec>(schema: T): {
  oneOf: readonly [T, { type: 'null' }]
  required?: true
} => ({ oneOf: [schema, { type: 'null' }] })

const nullableString = nullable({ type: 'string' })
const nullableJsonObject = nullable({ type: 'object', additionalProperties: true })
const nullableJsonArray = nullable({ type: 'array' })
const stepProperties = {
  step: { type: 'string', required: true, description: 'A concrete executable action.' },
  result: optionalNullable({ type: 'string' }),
} as const
const testCaseProperties = {
  id: { type: 'string', required: true },
  identifier: { type: 'string', required: true },
  project_id: { type: 'string', required: true },
  folder_id: nullableString,
  name: { type: 'string', required: true },
  description: nullableString,
  preconditions: nullableString,
  priority: { type: 'string', enum: PRIORITIES, required: true },
  state: { type: 'string', enum: CASE_STATES, required: true },
  test_case_type: { type: 'string', enum: CASE_TYPES, required: true },
  template: { type: 'string', enum: TEMPLATES, required: true },
  feature: nullableString,
  scenario: nullableString,
  background: nullableString,
  automation_status: { type: 'string', enum: AUTOMATION_STATES, required: true },
  custom_fields: nullableJsonObject,
  issues: nullableJsonArray,
  owner_id: nullableString,
  created_by: { type: 'string', required: true },
  last_updated_by: nullableString,
  version: { type: 'integer', required: true },
  created_at: nullableString,
  updated_at: nullableString,
  steps: {
    type: 'array', required: true, items: {
      type: 'object', additionalProperties: false, properties: {
        id: { type: 'string', required: true },
        step_number: { type: 'integer', required: true },
        action: { type: 'string', required: true },
        expected_result: nullableString,
      },
    },
  },
  tags: { type: 'array', items: { type: 'string' }, required: true },
} as const satisfies Record<string, ParameterPropertySpec>
const caseValue = {
  type: 'object', additionalProperties: false, required: true, properties: testCaseProperties,
} as const
const operation = {
  type: 'string', enum: ['testcase.case.lookup', 'testcase.case.create', 'testcase.case.update'], required: true,
} as const
const eventType = { type: 'string', enum: ['testcase/case.read', 'testcase/case.saved'], required: true } as const
const outputSchema = {
  type: 'object', additionalProperties: false, properties: {
    protocol: { type: 'string', const: DOMAIN_PROTOCOL, required: true },
    domain: { type: 'string', const: DOMAIN_ID, required: true },
    plugin: { type: 'string', const: PLUGIN_ID, required: true },
    runId: { type: 'string', required: true },
    schema: { type: 'string', const: TESTCASE_SCHEMA, required: true },
    eventType,
    operation,
    argument_digest: { type: 'string', required: true },
    sessionSeq: { type: 'integer', const: -1, required: true },
    toolCallId: { type: 'string', required: true },
    rootCallId: { type: 'string', required: true },
    correlationId: { type: 'string', required: true },
    recordedAt: { type: 'string', required: true },
    data: { type: 'object', additionalProperties: false, required: true, properties: { testCase: caseValue } },
    view: {
      type: 'object', additionalProperties: false, required: true, properties: {
        kind: { type: 'string', const: 'testcase-case', required: true }, eventType, operation,
        testCase: caseValue,
        sourceOfTruth: { type: 'string', const: 'postgresql', required: true },
        recorded: { type: 'string', const: 'in_memory_committed', required: true },
      },
    },
  },
} as const
function outputCompatible(_value: TestcaseOperationMeta, _checked: InferValue<typeof outputSchema>): void { /* Compile-time DTO check. */ }
const output = {
  schema: outputSchema,
  render: (_args: never, value: InferValue<typeof outputSchema>) => [{ type: 'text' as const, text: renderResult(value) }],
  presentationMeta: (_args: never, value: InferValue<typeof outputSchema>) => value as JsonValue,
} as const

const caseFields = {
  name: { type: 'string', description: 'Non-empty case name, at most 500 characters.' },
  description: optionalNullable({ type: 'string' }),
  preconditions: optionalNullable({ type: 'string' }),
  priority: { type: 'string', enum: PRIORITIES },
  status: { type: 'string', enum: CASE_STATES },
  case_type: { type: 'string', enum: CASE_TYPES },
  test_case_steps: { type: 'array', items: { type: 'object', additionalProperties: false, properties: stepProperties } },
  feature: optionalNullable({ type: 'string' }),
  scenario: optionalNullable({ type: 'string' }),
  background: optionalNullable({ type: 'string' }),
  automation_status: { type: 'string', enum: AUTOMATION_STATES },
  custom_fields: optionalNullable({ type: 'object', additionalProperties: true }),
  issues: optionalNullable({ type: 'array' }),
  tags: { type: 'array', items: { type: 'string' } },
} as const

function renderResult(value: TestcaseOperationMeta): string {
  const testCase = value.data.testCase
  if (value.eventType === 'testcase/case.read') {
    return `Found test case ${testCase.identifier} (${testCase.id}), version ${testCase.version}. No save was performed.\n${JSON.stringify(testCase)}`
  }
  return `Saved test case ${testCase.identifier} (${testCase.id}), version ${testCase.version}.\n${JSON.stringify(testCase)}`
}

export function createTestcaseTools(transport: ToolTransport): ToolDefinition[] {
  async function execute(operation: TestcaseOperation, raw: unknown, exec: ToolRunContext): Promise<TestcaseOperationMeta> {
    const identity = executionIdentity(exec)
    const binding = transport.bindings.get(RUNTIME_PROTOCOL, identity.sessionId, identity.callId)
    if (operation === 'testcase.case.update' && typeof raw === 'object' && raw !== null && 'folder_id' in raw) {
      throw new TestcaseDomainError('[invalid_input] TestCase updates cannot change folder_id', 'invalid_input')
    }
    let parsed: LookupArguments | CreateArguments | UpdateArguments
    try {
      parsed = operation === 'testcase.case.lookup' ? lookupArgumentsSchema.parse(raw)
        : operation === 'testcase.case.create' ? createArgumentsSchema.parse(raw) : updateArgumentsSchema.parse(raw)
    } catch (error: unknown) {
      asTurnArgumentsError(error)
    }
    const result = await transport.provider.execute(binding, operation, stripUndefined(parsed), identity)
    const eventType = operation === 'testcase.case.lookup' ? 'testcase/case.read' : 'testcase/case.saved'
    return {
      protocol: DOMAIN_PROTOCOL, domain: DOMAIN_ID, plugin: PLUGIN_ID, runId: binding.runId, schema: TESTCASE_SCHEMA,
      eventType, operation, argument_digest: createHash('sha256').update(canonicalJson(parsed)).digest('hex'),
      sessionSeq: -1, toolCallId: identity.callId, rootCallId: identity.rootCallId,
      correlationId: identity.rootCallId, recordedAt: transport.now(), data: { testCase: result.testCase },
      view: { kind: 'testcase-case', eventType, operation, testCase: result.testCase, sourceOfTruth: 'postgresql', recorded: 'in_memory_committed' },
    }
  }
  return [
    defineTool({
      name: 'testcase_case_lookup',
      description: 'Read exactly one existing TestCase by id or identifier (exactly one required). Returns current authoritative content and version. Never creates or updates it.',
      parameters: {
        id: { type: 'string', description: 'TestCase UUID; mutually exclusive with identifier.' },
        identifier: { type: 'string', description: 'Human-readable case identifier; mutually exclusive with id.' },
      },
      output,
      execute: (args, exec) => execute('testcase.case.lookup', args, exec),
      presentCall: () => ({ card: 'generic', title: 'Read test case', kind: 'read' }),
    }),
    defineTool({
      name: 'testcase_case_create',
      description: 'Persist one complete TestCase only after the user explicitly asks to save it. Regular template requires executable steps. BDD requires feature and scenario. Never accepts project, folder, owner or credentials.',
      parameters: {
        ...caseFields, name: { type: 'string', required: true, description: 'Non-empty case name.' },
        priority: { ...caseFields.priority, required: true }, status: { ...caseFields.status, required: true },
        case_type: { ...caseFields.case_type, required: true }, template: { type: 'string', enum: TEMPLATES, required: true },
        automation_status: { ...caseFields.automation_status, required: true }, tags: { ...caseFields.tags, required: true },
      },
      output,
      execute: (args, exec) => execute('testcase.case.create', args, exec),
      presentCall: () => ({ card: 'generic', title: 'Save test case', kind: 'edit' }),
    }),
    defineTool({
      name: 'testcase_case_update',
      description: 'Persist explicit replacements to one TestCase using id and its current expected_version. Look up first. Steps and tags are complete replacements. Cannot change project or folder. Omit unchanged fields.',
      parameters: {
        id: { type: 'string', required: true }, expected_version: { type: 'integer', required: true },
        folder_id: { type: 'string', description: 'Forbidden: updates cannot move a TestCase to another folder.' },
        ...caseFields,
      },
      output,
      execute: (args, exec) => execute('testcase.case.update', args, exec),
      presentCall: () => ({ card: 'generic', title: 'Update test case', kind: 'edit' }),
    }),
  ]
}

function stripUndefined(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(stripUndefined)
  if (value instanceof Date) return value.toISOString()
  if (typeof value === 'object' && value !== null) {
    return Object.fromEntries(Object.entries(value).filter(([, child]) => child !== undefined).map(([key, child]) => [key, stripUndefined(child)]))
  }
  return value
}

export function asTurnArgumentsError(error: unknown): never {
  if (error instanceof TestcaseDomainError) throw error
  if (error instanceof Error && error.name === 'ZodError') {
    throw new TestcaseDomainError('[invalid_input] tool arguments violate the testcase contract; check required fields, template and expected_version', 'invalid_input')
  }
  throw error
}
