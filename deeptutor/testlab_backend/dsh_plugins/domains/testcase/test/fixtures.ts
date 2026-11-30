import { LlmAdapter, ToolCallId, createToolResultMessage, type GenerateOptions, type StreamChunk } from '@deepseek-ai/dsh-llm'
import { Session, SessionId, type SessionEvent } from '@deepseek-ai/dsh-session'
import type { JsonValue } from '@deepseek-ai/dsh-util-values'
import type { SessionRuntimeBinding, TestcaseOperationMeta, TestCaseDto } from '../src/contracts.ts'
import { createHash } from 'node:crypto'
import { canonicalJson, DOMAIN_ID, DOMAIN_PROTOCOL, PLUGIN_ID, TESTCASE_SCHEMA } from '../src/contracts.ts'

export const BINDING: SessionRuntimeBinding = {
  protocol: 'testlab.runtime.v1',
  domain: 'testcase',
  runId: 'run-test',
  sessionId: 'session-test',
  projectId: 'project-test',
  userId: 'user-test',
}

export function makeCase(overrides: Partial<TestCaseDto> = {}): TestCaseDto {
  return {
    id: 'case-1', identifier: 'TC-001', project_id: BINDING.projectId, folder_id: null,
    name: 'A complete test case', description: null, preconditions: null,
    priority: 'medium', state: 'new', test_case_type: 'functional', template: 'test_case',
    feature: null, scenario: null, background: null, automation_status: 'not_automated',
    custom_fields: null, issues: null, owner_id: null, created_by: BINDING.userId,
    last_updated_by: BINDING.userId, version: 1,
    created_at: '2026-11-23T00:00:00Z', updated_at: '2026-11-23T00:00:00Z',
    steps: [{ id: 'step-1', step_number: 1, action: 'Open the form', expected_result: 'The form opens' }],
    tags: ['smoke'], ...overrides,
  }
}

export function createArguments() {
  return {
    name: 'A complete test case', priority: 'medium', status: 'new',
    case_type: 'functional', template: 'test_case', automation_status: 'not_automated',
    test_case_steps: [{ step: 'Open the form', result: 'The form opens' }], tags: [],
    custom_fields: { nested: [true, null, 1] }, issues: [],
  }
}

export function operationMeta(callId: string, testCase = makeCase()): TestcaseOperationMeta {
  return {
    protocol: DOMAIN_PROTOCOL, domain: DOMAIN_ID, plugin: PLUGIN_ID,
    runId: BINDING.runId, schema: TESTCASE_SCHEMA,
    eventType: 'testcase/case.saved', operation: 'testcase.case.create', sessionSeq: -1,
    argument_digest: createHash('sha256').update(canonicalJson({ name: testCase.name })).digest('hex'),
    toolCallId: callId, rootCallId: callId, correlationId: callId,
    recordedAt: '2026-11-23T00:00:00Z', data: { testCase },
    view: {
      kind: 'testcase-case', eventType: 'testcase/case.saved', operation: 'testcase.case.create',
      testCase, sourceOfTruth: 'postgresql', recorded: 'in_memory_committed',
    },
  }
}

export function toolResultEvent(session: Session, meta: TestcaseOperationMeta, overrides: { runId?: string; toolCallId?: string } = {}): SessionEvent<'tool/result'> {
  const record = JSON.parse(JSON.stringify({
    ...meta,
    ...overrides.runId === undefined ? {} : { runId: overrides.runId },
  })) as JsonValue
  session.append('tool/result', {
    turn: 1, step: 1,
    message: createToolResultMessage({
      callId: ToolCallId(overrides.toolCallId ?? meta.toolCallId),
      content: [{ type: 'text', text: 'committed' }], isError: false,
    }),
    meta: record,
  }, { surfaceOp: 'append' })
  const event = session.snapshotEvents().at(-1)
  if (event?.type !== 'tool/result') throw new Error('expected a committed tool result')
  return event
}

export function makeSession(id = BINDING.sessionId): Session {
  return Session.create(SessionId(id))
}

export function scriptedToolCall(callId: string, name: string, args: unknown): StreamChunk[] {
  return [
    { type: 'block-start', index: 0, blockType: 'tool-call' },
    {
      type: 'block-end', index: 0,
      block: { type: 'tool-call', id: ToolCallId(callId), name, arguments: JSON.stringify(args) },
    },
    { type: 'usage', usage: { inputTokens: 1, outputTokens: 1 } },
    { type: 'finish', reason: { kind: 'tool-calls' } },
  ]
}

export function scriptedText(text: string): StreamChunk[] {
  return [
    { type: 'block-start', index: 0, blockType: 'text' },
    { type: 'text-delta', index: 0, text },
    { type: 'block-end', index: 0, block: { type: 'text', text } },
    { type: 'usage', usage: { inputTokens: 1, outputTokens: 1 } },
    { type: 'finish', reason: { kind: 'stop' } },
  ]
}

export class ScriptedAdapter extends LlmAdapter {
  readonly requests: GenerateOptions[] = []
  private readonly script: StreamChunk[][]
  constructor(script: StreamChunk[][]) {
    super()
    this.script = script
  }
  async *stream(options: GenerateOptions): AsyncIterable<StreamChunk> {
    this.requests.push(options)
    const entry = this.script.shift()
    if (entry === undefined) throw new Error('scripted model exhausted')
    for (const chunk of entry) {
      options.signal?.throwIfAborted()
      yield chunk
    }
  }
}

export async function until(predicate: () => boolean): Promise<void> {
  for (let count = 0; count < 1000; count += 1) {
    if (predicate()) return
    await new Promise(resolve => setTimeout(resolve, 1))
  }
  throw new Error('expected condition was not reached')
}
