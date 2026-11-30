import test from 'node:test'
import assert from 'node:assert/strict'
import { scenarioExecutionCandidate } from '../features/testlab/legacy/types/scenario.ts'
import { browserSafeConfigurable } from '../features/testlab/legacy/hooks/usePersistentThreadId.ts'

const scenario = { id: 'scenario-approved' }

test('scenario candidate retains the exact user selected origin without persisting credentials', () => {
  assert.deepEqual(scenarioExecutionCandidate(scenario, 'scenario-approved', ' http://127.0.0.1:8080/ '), {
    scenario_id: 'scenario-approved', base_url: 'http://127.0.0.1:8080',
  })
})

test('scenario candidate rejects wrong scenes, blank origins, and untrusted URL shapes', () => {
  const invalid = [
    '', 'https://example.com/health', 'https://example.com?token=unsafe',
    'https://user:pass@example.com', 'file:///etc/passwd', 'not-a-url',
  ]
  for (const url of invalid) assert.equal(scenarioExecutionCandidate(scenario, 'scenario-approved', url), null)
  assert.equal(scenarioExecutionCandidate(scenario, 'another-scenario', 'https://example.com'), null)
    assert.equal(scenarioExecutionCandidate(null, 'scenario-approved', 'https://example.com'), null)
})

test('browser persistence preserves bound candidates and resource IDs without arbitrary nested data', () => {
  const candidate = scenarioExecutionCandidate(scenario, 'scenario-approved', 'http://127.0.0.1:8080/')
  assert.ok(candidate)
  assert.deepEqual(browserSafeConfigurable({ configurable: {
    api_execution_candidate: candidate,
    llm_env_profile_id: 'profile-1', pentest_id: 'task-1', stale_object: { ignored: true },
    llm_api_key: 'must-not-pass', unnamed: 'must-not-pass',
  }}), {
    api_execution_candidate: candidate,
    llm_env_profile_id: 'profile-1', pentest_id: 'task-1',
  })
  assert.deepEqual(browserSafeConfigurable({ configurable: {
    api_execution_candidate: { ...candidate, extra_credential: 'blocked' },
  }}), {})
})

