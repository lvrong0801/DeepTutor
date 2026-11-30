import { z } from 'zod'

const identifier = z.string().trim().min(1).max(128)
export const runtimeBindingSchema = z.strictObject({
  protocol: z.literal('testlab.infra.runtime.v1'), runId: identifier,
  projectId: identifier, userId: identifier, sessionId: identifier,
  targetId: z.uuid(), targetName: identifier,
  workspaceRoot: z.string().min(1).max(2048),
  databaseFile: z.string().min(1).max(2048),
  queryMaxBytes: z.number().int().min(64).max(16_384).default(8192),
})
export type InfraBinding = z.infer<typeof runtimeBindingSchema>
export const queryResultSchema = z.strictObject({
  schema: z.literal('infra/sql-result.v1'), runId: identifier,
  projectId: identifier, userId: identifier, targetId: z.uuid(), targetName: identifier,
  toolCallId: identifier, outcome: z.enum(['completed', 'failed']), rowCount: z.number().int().min(0),
  columns: z.array(z.string().max(512)), truncated: z.boolean(), allowWrite: z.literal(false),
})
export type InfraQueryResult = z.infer<typeof queryResultSchema>

export function parseInfraBinding(value: unknown): Readonly<InfraBinding> {
  return Object.freeze(runtimeBindingSchema.parse(value))
}
