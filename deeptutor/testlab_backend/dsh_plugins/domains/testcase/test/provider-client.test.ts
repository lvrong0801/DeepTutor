import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { TestcaseProviderClient } from '../src/provider-client.ts'
import { BINDING, createArguments, makeCase } from './fixtures.ts'

const GRANT = 'Bearer test-only-scoped-grant-1234567890'
async function protocolReply(request: Request, outcome: 'committed' | 'pending' | 'unknown', crossCorrelated = false): Promise<Response> {
  const { requestId } = await request.clone().json() as { requestId: string }
  return new Response(JSON.stringify({
    protocol: 'testlab.provider.v1',
    requestId: crossCorrelated ? '00000000-0000-4000-8000-000000000000' : requestId,
    outcome,
    ...(outcome === 'committed' ? { testCase: makeCase() } : {
      operation: 'testcase.case.create', idempotencyKey: '00000000-0000-4000-8000-000000000001',
    }),
  }), { status: 200, headers: { 'Content-Type': 'application/json' } })
}

async function execute(client: TestcaseProviderClient, operation: 'testcase.case.lookup' | 'testcase.case.create' = 'testcase.case.create') {
  return client.execute(BINDING, operation, createArguments(), {
    callId: 'call-1', rootCallId: 'call-1', signal: new AbortController().signal,
  })
}

describe('Provider transport readback', () => {
  it('preserves the operation key across retries but separates a new call or payload', async () => {
    const bodies: Array<{ requestId: string; idempotencyKey: string }> = []
    const client = new TestcaseProviderClient({
      endpoint: 'http://127.0.0.1:8200', requestTimeoutMs: 1000, reconciliationTimeoutMs: 0,
      authorize: async () => ({ authorization: GRANT }),
      fetch: async (input, init) => {
        const body = JSON.parse(String(init?.body)) as { requestId: string; idempotencyKey: string }
        bodies.push(body)
        return new Response(JSON.stringify({ protocol: 'testlab.provider.v1', requestId: body.requestId, outcome: 'committed', testCase: makeCase() }), { headers: { 'Content-Type': 'application/json' } })
      },
    })
    await execute(client)
    await execute(client)
    assert.equal(bodies[0]!.idempotencyKey, bodies[1]!.idempotencyKey)
    assert.notEqual(bodies[0]!.requestId, bodies[1]!.requestId)
    assert.match(bodies[0]!.idempotencyKey, /^[0-9a-f-]{36}$/)
    await client.execute(BINDING, 'testcase.case.create', createArguments(), { callId: 'call-2', rootCallId: 'call-2', signal: new AbortController().signal })
    assert.notEqual(bodies[2]!.idempotencyKey, bodies[0]!.idempotencyKey)
    await client.execute(BINDING, 'testcase.case.create', { ...createArguments(), name: 'Different canonical payload' }, { callId: 'call-1', rootCallId: 'call-1', signal: new AbortController().signal })
    assert.notEqual(bodies[3]!.idempotencyKey, bodies[0]!.idempotencyKey)
  })

  it('performs exactly one readback using the identical complete original request', async () => {
    const requests: Request[] = []
    const client = new TestcaseProviderClient({
      endpoint: 'http://localhost:8200/', requestTimeoutMs: 1000, reconciliationTimeoutMs: 1000,
      authorize: async () => ({ authorization: GRANT }),
      fetch: async (input, init) => {
        const request = new Request(input, init)
        requests.push(request)
        return requests.length === 1 ? new Response(null, { status: 503 }) : protocolReply(request, 'committed')
      },
    })
    const result = await execute(client)
    assert.equal(result.outcome, 'committed')
    assert.equal(requests.length, 2)
    assert.equal(await requests[0]!.text(), await requests[1]!.text())
    assert.equal(requests[0]!.headers.get('Authorization'), requests[1]!.headers.get('Authorization'))
  })

  it('does not reconcile lookup transport failures', async () => {
    let calls = 0
    const client = new TestcaseProviderClient({
      endpoint: 'http://127.0.0.1:8200', requestTimeoutMs: 1000, reconciliationTimeoutMs: 1000,
      authorize: async () => ({ authorization: GRANT }),
      fetch: async () => { calls += 1; return new Response(null, { status: 503 }) },
    })
    await assert.rejects(execute(client, 'testcase.case.lookup'), error => {
      assert.equal((error as { code?: string }).code, 'unavailable')
      return true
    })
    assert.equal(calls, 1)
  })

  it('keeps pending/unknown terminal and never manufactures committed data', async () => {
    let calls = 0
    const client = new TestcaseProviderClient({
      endpoint: 'http://127.0.0.1:8200', requestTimeoutMs: 1000, reconciliationTimeoutMs: 1000,
      authorize: async () => ({ authorization: GRANT }),
      fetch: async input => {
        calls += 1
        return protocolReply(new Request(input), calls === 1 ? 'pending' : 'unknown')
      },
    })
    await assert.rejects(execute(client), /write_outcome_unknown/)
    assert.equal(calls, 2)
  })

  it('rejects a readback correlated to a different request', async () => {
    let calls = 0
    const client = new TestcaseProviderClient({
      endpoint: 'http://127.0.0.1:8200', requestTimeoutMs: 1000, reconciliationTimeoutMs: 1000,
      authorize: async () => ({ authorization: GRANT }),
      fetch: async input => {
        calls += 1
        return protocolReply(new Request(input), calls === 1 ? 'pending' : 'committed', calls === 2)
      },
    })
    await assert.rejects(execute(client), /write_outcome_unknown/)
    assert.equal(calls, 2)
  })

  it('does not issue a reconciliation when its configured budget is zero', async () => {
    let calls = 0
    const client = new TestcaseProviderClient({
      endpoint: 'http://127.0.0.1:8200', requestTimeoutMs: 1000, reconciliationTimeoutMs: 0,
      authorize: async () => ({ authorization: GRANT }),
      fetch: async () => { calls += 1; return new Response(null, { status: 503 }) },
    })
    await assert.rejects(execute(client))
    assert.equal(calls, 1)
  })
})
