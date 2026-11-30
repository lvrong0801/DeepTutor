import type { SessionHandle } from '@deepseek-ai/dsh-session-persistence'
import type { SessionRuntimeBinding } from '../contracts.ts'
import { readPersistedBridgeTail as readPersistedPortTail } from '../bridge.ts'
import { bindTestcaseReplay } from './events.ts'

export { bindTestcaseReplay } from './events.ts'

/** A version-sensitive SessionHandle at this boundary; pure tail folding is below it. */
export async function readPersistedBridgeTail(
  handle: Pick<SessionHandle, 'read' | 'close'>,
  binding: SessionRuntimeBinding,
  offset = 0,
  limit = 1024,
): Promise<ReturnType<typeof readPersistedPortTail>> {
  const reader = bindTestcaseReplay(handle, binding)
  try {
    return await readPersistedPortTail({
      read: (from, size) => reader.read(from, size),
    }, offset, limit)
  } finally {
    await handle.close()
  }
}
