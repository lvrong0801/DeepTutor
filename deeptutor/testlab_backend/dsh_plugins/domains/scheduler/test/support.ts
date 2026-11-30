import { LlmAdapter, ToolCallId } from '@deepseek-ai/dsh-llm'
import type { GenerateOptions, StreamChunk } from '@deepseek-ai/dsh-llm'
export class LocalAdapter extends LlmAdapter {
  constructor(private readonly script: StreamChunk[][]) { super() }
  async *stream(options: GenerateOptions): AsyncIterable<StreamChunk> {
    const chunks = this.script.shift()
    if (!chunks) throw new Error('empty scheduler model fixture')
    for (const chunk of chunks) { options.signal?.throwIfAborted(); yield chunk }
  }
}
export function toolCall(id: string, args: unknown): StreamChunk[] {
  return [
    { type: 'block-start', index: 0, blockType: 'tool-call' },
    { type: 'block-end', index: 0, block: { type: 'tool-call', id: ToolCallId(id), name: 'mcp__testlab_scheduler__run_task_now', arguments: JSON.stringify(args) } },
    { type: 'finish', reason: { kind: 'tool-calls' } },
  ]
}
export const text = (value: string): StreamChunk[] => [
  { type: 'block-start', index: 0, blockType: 'text' },
  { type: 'block-end', index: 0, block: { type: 'text', text: value } },
  { type: 'finish', reason: { kind: 'stop' } },
]
export async function until(predicate: () => boolean) {
  for (let i = 0; i < 1000; i++) {
    if (predicate()) return
    await new Promise(resolve => setTimeout(resolve, 5))
  }
  throw new Error('scheduler tool result was not produced')
}
