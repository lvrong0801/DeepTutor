import { basename, relative, resolve } from 'node:path'
import { realpathSync, statSync } from 'node:fs'
import { z } from 'zod'
import type { Context } from '@deepseek-ai/cordis'
import type { SessionEvent } from '@deepseek-ai/dsh-session'
import type { AndroidBinding } from './contracts.ts'

export const SCRIPT_TOOL_NAME = 'mcp__testlab_android__execute_android_script'
export const SCRIPT_PROJECTION_KEY = 'android-script-executions'
const runSchema = z.strictObject({
  schema: z.literal('android/script-execution.v1'), runId: z.string().min(1).max(128),
  projectId: z.string().min(1).max(128), userId: z.string().min(1).max(128),
  toolCallId: z.string().min(1).max(256), deviceId: z.string().min(1).max(128),
  scriptName: z.string().min(1).max(512), outcome: z.enum(['completed', 'failed']),
  returnCode: z.number().int().nullable(), durationMs: z.number().int().min(0).nullable(),
  errorMessage: z.string().max(4000).nullable(), reportAttached: z.boolean(),
})
export type AndroidScriptRun = z.infer<typeof runSchema>
const selectedCallSchema = z.strictObject({ toolCallId: z.string().min(1).max(256), deviceId: z.string().min(1).max(128) })
type State = { runs: AndroidScriptRun[]; selectedCalls: z.infer<typeof selectedCallSchema>[] }

function authorizedScript(binding: AndroidBinding, path: string): boolean {
  if (binding.scriptWorkspace === undefined) return false
  try {
    const root = realpathSync(binding.scriptWorkspace)
    const full = realpathSync(resolve(root, path))
    const child = relative(root, full)
    return child !== '' && child !== '.' && !child.startsWith('..')
      && !requireAbsolute(child) && statSync(full).isFile()
      && ['.js', '.mjs', '.cjs', '.ts', '.tsx'].includes(full.slice(full.lastIndexOf('.')).toLowerCase())
  } catch { return false }
}
function requireAbsolute(path: string): boolean { return path.startsWith('/') || /^[A-Za-z]:[\\/]/.test(path) }

/** Validate the existing tool's input before its real Python/Vitest process starts. */
export function authorizeScriptArguments(binding: AndroidBinding, value: unknown): boolean {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const args = value as Record<string, unknown>
  const allowed = new Set(['local_script_path', 'project_identifier', 'device_id', 'reporter', 'timeout_seconds'])
  if (Object.keys(args).some(key => !allowed.has(key))) return false
  if (typeof args.local_script_path !== 'string' || !authorizedScript(binding, args.local_script_path)) return false
  if (args.project_identifier !== binding.projectId) return false
  if (typeof args.device_id !== 'string' || !binding.deviceIds.includes(args.device_id)) return false
  if (args.reporter !== undefined && (typeof args.reporter !== 'string' || args.reporter.length > 64)) return false
  if (args.timeout_seconds !== undefined && (!Number.isInteger(args.timeout_seconds)
    || Number(args.timeout_seconds) < 1 || Number(args.timeout_seconds) > binding.scriptTimeoutSeconds)) return false
  return true
}

export function scriptMetadataFromToolRun(binding: AndroidBinding, event: SessionEvent, deviceId: string): AndroidScriptRun | undefined {
  const detail = event.data as any
  const message = detail?.message
  if (!message || message.isError || detail.error !== undefined) return undefined
  const text = (message.content ?? []).filter((block: any) => block.type === 'text')
    .map((block: any) => block.text ?? '').join('\n')
  if (!text) return undefined
  const outer = JSON.parse(text)
  const data = typeof outer.result === 'string' ? JSON.parse(outer.result) : outer.result ?? outer
  if (typeof data.success !== 'boolean') throw new Error('existing Android script result has no success state')
  const completed = data.success && data.return_code === 0
  return runSchema.parse({
    schema: 'android/script-execution.v1', runId: binding.runId,
    projectId: binding.projectId, userId: binding.userId, toolCallId: message.toolCallId,
    deviceId, scriptName: basename(String(data.script_path ?? '')),
    outcome: completed ? 'completed' : 'failed', returnCode: data.return_code ?? null,
    durationMs: Number.isFinite(data.duration_seconds) ? Math.round(data.duration_seconds * 1000) : null,
    errorMessage: data.error ?? null, reportAttached: Boolean(data.report_attachment),
  })
}

export function registerAndroidScriptProjection(ctx: Context, binding: AndroidBinding) {
  const registry = ctx.get('sessionProjections', false)
  if (registry === undefined) throw new Error('Android script projection registry is unavailable')
  return registry.register({
    key: SCRIPT_PROJECTION_KEY, stateVersion: 1, init: () => ({ runs: [], selectedCalls: [] }),
    stateSchema: z.object({ runs: z.array(runSchema), selectedCalls: z.array(selectedCallSchema) }),
    apply: (state: State, event: SessionEvent): State => {
      if (event.type === 'tool/call' && event.data.name === SCRIPT_TOOL_NAME) {
        try {
          const args = JSON.parse(event.data.arguments)
          if (!authorizeScriptArguments(binding, args)) return state
          return { ...state, selectedCalls: [...state.selectedCalls, { toolCallId: event.data.callId, deviceId: args.device_id }] }
        } catch { return state }
      }
      if (event.type !== 'tool/result') return state
      const selected = state.selectedCalls.find(call => call.toolCallId === (event.data as any).message?.toolCallId)
      if (selected === undefined) return state
      const result = scriptMetadataFromToolRun(binding, event, selected.deviceId)
      return result === undefined ? state : { ...state, runs: [...state.runs, result] }
    },
    wire: { viewSchema: z.object({ runs: z.array(runSchema) }), view: (state: State) => ({ runs: state.runs }) },
  })
}
