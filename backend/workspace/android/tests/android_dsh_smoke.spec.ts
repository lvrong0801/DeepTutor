import { writeFileSync } from 'node:fs'
import { test, expect } from 'vitest'

test('DSH forwards an authorized local Android fixture without device or model access', () => {
  const proofFile = process.env.TESTLAB_ANDROID_PROOF
  if (!proofFile) throw new Error('proof file must belong to the isolated workspace')
  const deviceId = process.env.MIDSCENE_ANDROID_DEVICE_ID
  expect(deviceId).toBe('emulator-5554')
  expect(process.env.ANDROID_TEST_REPORT_DIR).toBeTruthy()
  writeFileSync(proofFile, JSON.stringify({ runner: 'actual-vitest', deviceId }))
})
