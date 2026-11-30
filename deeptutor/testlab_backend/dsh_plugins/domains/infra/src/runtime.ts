import { relative } from 'node:path'
import { realpathSync, statSync } from 'node:fs'
import { z } from 'zod'
import type { Context } from '@deepseek-ai/cordis'
import type { SessionEvent } from '@deepseek-ai/dsh-session'
import { type InfraBinding, type InfraQueryResult, queryResultSchema } from './contracts.ts'

export const SQL_TOOL_NAME = 'mcp__testlab_infra__run_sql_query'
export const SQL_PROJECTION_KEY = 'infra-sql-results'
type State = { results: InfraQueryResult[]; selectedCalls: string[] }

function authorizedDatabase(binding: InfraBinding): boolean {
  try {
    const root = realpathSync(binding.workspaceRoot)
    const file = realpathSync(binding.databaseFile)
    const child = relative(root, file)
    return child !== '' && !child.startsWith('..') && statSync(file).isFile()
  } catch { return false }
}

/** No SQL execution here. This restricts only calls to the original MCP tool. */
export function authorizeSqlArguments(binding: InfraBinding, value: unknown): boolean {
  if (!authorizedDatabase(binding) || !value || typeof value !== 'object' || Array.isArray(value)) return false
  const args = value as Record<string, unknown>
  if (Object.keys(args).some(key => !['project_identifier', 'target_name', 'sql', 'write'].includes(key))) return false
  if (args.project_identifier !== binding.projectId || args.target_name !== binding.targetName) return false
  if (args.write !== undefined && args.write !== false) return false
  return typeof args.sql === 'string' && Buffer.byteLength(args.sql, 'utf8') <= binding.queryMaxBytes
    && /^\s*(?:select|explain)\b/i.test(args.sql)
}

export function metadataFromSqlResult(binding: InfraBinding, event: SessionEvent): InfraQueryResult | undefined {
  const detail = event.data as any
  const message = detail?.message
  if (!message || message.isError || detail.error !== undefined) return undefined
  const text = (message.content ?? []).filter((block: any) => block.type === 'text')
    .map((block: any) => block.text ?? '').join('\n')
  if (!text) return undefined
  const outer = JSON.parse(text)
  const result = typeof outer.result === 'string' ? JSON.parse(outer.result) : outer.result ?? outer
  if (typeof result.success !== 'boolean') throw new Error('original SQL bridge omitted its success state')
  return queryResultSchema.parse({
    schema: 'infra/sql-result.v1', runId: binding.runId, projectId: binding.projectId, userId: binding.userId,
    targetId: binding.targetId, targetName: binding.targetName, toolCallId: message.toolCallId,
    outcome: result.success ? 'completed' : 'failed', rowCount: result.success ? result.row_count : 0,
    columns: result.success ? result.columns ?? [] : [], truncated: result.truncated === true,
    allowWrite: false,
  })
}

export function registerInfraSqlProjection(ctx: Context, binding: InfraBinding) {
  const registry = ctx.get('sessionProjections', false)
  if (registry === undefined) throw new Error('infra SQL projection registry is unavailable')
  return registry.register({
    key: SQL_PROJECTION_KEY, stateVersion: 1, init: () => ({ results: [], selectedCalls: [] }),
    stateSchema: z.object({ results: z.array(queryResultSchema), selectedCalls: z.array(z.string()) }),
    apply: (state: State, event: SessionEvent): State => {
      if (event.type === 'tool/call') {
        if (event.data.name !== SQL_TOOL_NAME) return state
        try {
          if (!authorizeSqlArguments(binding, JSON.parse(event.data.arguments))) return state
          return { ...state, selectedCalls: [...state.selectedCalls, event.data.callId] }
        } catch { return state }
      }
      if (event.type !== 'tool/result' || !state.selectedCalls.includes((event.data as any).message?.toolCallId)) return state
      const result = metadataFromSqlResult(binding, event)
      return result === undefined ? state : { ...state, results: [...state.results, result] }
    },
    wire: { viewSchema: z.object({ results: z.array(queryResultSchema) }), view: (state: State) => ({ results: state.results }) },
  })
}
